"""Encrypted-chunk disk cache + decrypting reads.

Disk layout: <root>/<msg_id>/<chunk index>  - the bytes as Telegram stores them: ENCRYPTED for files added to Vaelo, so no
plaintext of those is left on disk. Files imported from other chats are not encrypted anywhere and are cached as they are.
`read()` turns a plaintext byte range into the right encrypted chunks (cache first, else Telegram via the
bridge), decrypts and verifies each one, and cuts out exactly the requested bytes. Sequential reads trigger
prefetch of the next chunks - that is what makes video playback smooth.
"""
import concurrent.futures
import logging
import os
import shutil
import threading
import time
from pathlib import Path

from . import crypto
from .config import CHUNK_ENC, CHUNK_PLAIN, PREFETCH

log = logging.getLogger("cache")
EVICT_EVERY = 50          # puts between size checks
EVICT_TO = 0.9            # evict down to 90 % of the limit


class ChunkCache:
    def __init__(self, root, bridge, max_bytes: int, prefetch: int = PREFETCH, workers: int = 8, parts_lookup=None):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.bridge = bridge
        self.parts_lookup = parts_lookup              # node id -> parts list of a multi-part file
        self.max_bytes = max_bytes
        self.prefetch = prefetch
        self._pool = concurrent.futures.ThreadPoolExecutor(max_workers=workers, thread_name_prefix="prefetch")
        self._rpool = concurrent.futures.ThreadPoolExecutor(max_workers=workers, thread_name_prefix="rangeread")   # for big range reads
        self._mu = threading.Lock()
        self._inflight: dict[tuple[int, int], concurrent.futures.Future] = {}
        self._last_end: dict[int, int] = {}
        self._pending: set[concurrent.futures.Future] = set()
        self._puts = 0
        self._size = sum(f.stat().st_size for f in self.root.rglob("*") if f.is_file())

    # ---------- disk ----------
    def _path(self, msg_id: int, idx: int) -> Path:
        return self.root / str(msg_id) / str(idx)

    def get(self, msg_id: int, idx: int):
        p = self._path(msg_id, idx)
        for _ in range(100):
            try:
                data = p.read_bytes()
                break
            except FileNotFoundError:
                return None
            except PermissionError:                       # Windows: another thread is putting this chunk in place right now
                time.sleep(0.01)
        else:
            return None                                   # still not readable: fetch it again
        try:
            os.utime(p)                                   # touch -> LRU
        except OSError:
            pass
        return data

    def put(self, msg_id: int, idx: int, data: bytes) -> None:
        p = self._path(msg_id, idx)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + f".tmp{threading.get_ident()}")
        tmp.write_bytes(data)
        with self._mu:
            old = p.stat().st_size if p.exists() else 0
            try:
                os.replace(tmp, p)                        # never a half-written chunk
            except PermissionError:
                if not p.exists():
                    raise
                tmp.unlink(missing_ok=True)               # Windows: a reader has this chunk open, so it is already there
                return
            self._size += len(data) - old
            self._puts += 1
            due = self._puts % EVICT_EVERY == 0 or self._size > self.max_bytes * 1.2
        if due:
            self.evict()

    def evict(self) -> None:
        with self._mu:
            if self._size <= self.max_bytes:
                return
            files = sorted((f for f in self.root.rglob("*") if f.is_file() and ".tmp" not in f.name),
                           key=lambda f: f.stat().st_mtime)
            target = int(self.max_bytes * EVICT_TO)
            for f in files:
                if self._size <= target:
                    break
                try:
                    n = f.stat().st_size
                    f.unlink()
                    self._size -= n
                except OSError:
                    pass

    def drop(self, msg_id: int) -> None:
        d = self.root / str(msg_id)
        if d.exists():
            with self._mu:
                self._size -= sum(f.stat().st_size for f in d.rglob("*") if f.is_file())
            shutil.rmtree(d, ignore_errors=True)

    def size(self) -> int:
        return self._size

    # ---------- fetching ----------
    def _get_enc(self, msg_id: int, idx: int) -> bytes:
        """Encrypted chunk from disk or Telegram. A chunk is never fetched twice at the same time."""
        data = self.get(msg_id, idx)
        if data is not None:
            return data
        key = (msg_id, idx)
        with self._mu:
            fut = self._inflight.get(key)
            mine = fut is None
            if mine:
                fut = concurrent.futures.Future()
                self._inflight[key] = fut
        if not mine:
            return fut.result()
        try:
            data = self.get(msg_id, idx)                  # may have landed while we waited for the lock
            if data is None:
                data = self.bridge.read_enc_chunk(msg_id, idx)
                self.put(msg_id, idx, data)
            fut.set_result(data)
            return data
        except BaseException as e:
            fut.set_exception(e)
            raise
        finally:
            with self._mu:
                self._inflight.pop(key, None)

    def _prefetch_one(self, msg_id: int, idx: int) -> None:
        try:
            self._get_enc(msg_id, idx)
        except Exception as e:                            # prefetch is best effort; the real read will retry
            log.debug("prefetch %s/%s failed: %s", msg_id, idx, type(e).__name__)

    @staticmethod
    def _locate(node: dict, parts: list, i: int) -> tuple[int, int]:
        """Global chunk index -> (message holding it, chunk index inside that message). Fetch with the LOCAL index,
        decrypt with the GLOBAL one."""
        if not parts:
            return node["msg_id"], i
        for p in parts:
            if p["first_chunk"] <= i < p["first_chunk"] + p["n_chunks"]:
                return p["msg_id"], i - p["first_chunk"]
        raise crypto.InvalidTag()                          # no part holds this chunk: broken metadata, refuse

    def _parts(self, node: dict) -> list:
        if "parts" in node:                               # an earlier version (Meta.versions_of) carries its own parts
            return node["parts"]
        return self.parts_lookup(node["id"]) if (self.parts_lookup and node.get("id") is not None) else []

    def _start_prefetch(self, node: dict, parts: list, after: int, n_chunks: int) -> None:
        for i in range(after + 1, min(n_chunks, after + 1 + self.prefetch)):
            msg_id, idx = self._locate(node, parts, i)
            if self._path(msg_id, idx).exists():
                continue
            with self._mu:
                if (msg_id, idx) in self._inflight:
                    continue
            fut = self._pool.submit(self._prefetch_one, msg_id, idx)
            with self._mu:
                self._pending.add(fut)
            fut.add_done_callback(lambda f: self._pending.discard(f))

    def wait_idle(self, timeout: float = 30) -> None:
        with self._mu:
            futs = list(self._pending)
        concurrent.futures.wait(futs, timeout=timeout)

    # ---------- the read ----------
    def read(self, node: dict, file_key: bytes, offset: int, length: int) -> bytes:
        """`length` plaintext bytes at `offset` (clipped to the file). Raises crypto.InvalidTag on corruption.
        file_key None = a file imported from another chat: stored unencrypted, returned as it is."""
        size = node["size"]
        if offset < 0 or length <= 0 or offset >= size:
            return b""
        end = min(offset + length, size)
        uid = node["file_uid"]
        parts = self._parts(node)                         # looked up once per read, not once per chunk
        plain = file_key is None
        if plain and node.get("key_wrapped"):
            raise crypto.InvalidTag()                     # an encrypted file without its key: never hand out ciphertext
        step = CHUNK_ENC if plain else CHUNK_PLAIN        # file bytes held by one stored chunk
        total_enc = size if plain else crypto.enc_size(size)
        n = -(-size // CHUNK_ENC) if plain else crypto.chunk_count(size)
        first, last = offset // step, (end - 1) // step
        out = []
        # a range that needs several chunks: fetch the missing ones at the same time (one at a time costs a full Telegram round trip
        # each - a cold 4 MiB read took 9-12 s that way). Results are collected in order below.
        want = [self._locate(node, parts, i) for i in range(first, last + 1)]
        ahead = {}
        missing = [(m, j) for (m, j) in want if not self._path(m, j).exists()]
        if len(missing) > 1:
            ahead = {k: self._rpool.submit(self._get_enc, *k) for k in missing}
        for i in range(first, last + 1):
            m, j = self._locate(node, parts, i)
            blob = ahead[(m, j)].result() if (m, j) in ahead else self._get_enc(m, j)
            expect = CHUNK_ENC if i < n - 1 else total_enc - (n - 1) * CHUNK_ENC
            if len(blob) != expect:                       # truncated/oversized chunk: refuse, and don't keep it
                self.drop_chunk(m, j)
                raise crypto.InvalidTag()
            if plain:
                out.append(blob)
                continue
            try:
                out.append(crypto.decrypt_chunk(file_key, uid, i, blob, last=(i == n - 1)))
            except crypto.InvalidTag:
                self.drop_chunk(m, j)                     # maybe a bad download; the next read fetches it again
                raise
        data = b"".join(out)
        start = offset - first * step
        track = (node.get("id"), node["msg_id"])          # per file version
        with self._mu:
            sequential = self._last_end.get(track) == offset or offset == 0
            self._last_end[track] = end
        if sequential:
            self._start_prefetch(node, parts, last, n)
        return data[start:start + (end - offset)]

    def drop_chunk(self, msg_id: int, idx: int) -> None:
        p = self._path(msg_id, idx)
        try:
            n = p.stat().st_size
            p.unlink()
            with self._mu:
                self._size -= n
        except OSError:
            pass

    def close(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)
        self._rpool.shutdown(wait=False, cancel_futures=True)

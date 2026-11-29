"""Telethon in a background thread, with plain blocking methods for FUSE / uploader threads.

FUSE calls our code from many normal threads; Telethon is async and must live in ONE event loop. The client is
created INSIDE that loop. Every blocking call has a timeout; on timeout the Telegram call is cancelled.
The group peer is built from the stored id + access hash - never get_entity() (a fresh process doesn't know it).
"""
import asyncio
import concurrent.futures
import hashlib
import logging
import os
import threading
import time

from telethon.errors import (AuthKeyUnregisteredError, FileReferenceExpiredError, FloodWaitError,
                             SessionRevokedError, UserDeactivatedBanError, UserDeactivatedError)
from telethon.network import MTProtoSender
from telethon.tl.functions.upload import SaveBigFilePartRequest, SaveFilePartRequest
from telethon.tl.types import DocumentAttributeFilename, InputFile, InputFileBig

from . import telegram as tg
from .limiter import RateLimiter
from .upsource import FileRangeSource
from .config import CHUNK_ENC, UPLOAD_CONNECTIONS, UPLOAD_PER_CONN, UPLOAD_WORKERS

log = logging.getLogger("bridge")
MSG_TTL = 30 * 60
PART = 512 * 1024                      # upload part size (Telegram maximum)
BIG_FILE = 10 * 1024 * 1024            # above this Telegram wants SaveBigFilePart
POOL_IDLE_S = 60.0                     # extra upload connections stay open this long after the last upload
POOL_CHECK_S = 5.0                     # how often the idle check runs
_AUTH_LOST = (AuthKeyUnregisteredError, SessionRevokedError, UserDeactivatedError, UserDeactivatedBanError)


class AuthLost(Exception):
    """The user ended this session in Telegram (Settings > Devices) or the account was closed."""


class Bridge:
    def __init__(self, session_str: str, group_id: int, group_hash: int):
        self.loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self.loop.run_forever, daemon=True, name="tg-bridge")
        self._thread.start()
        self.group = tg.peer(group_id, group_hash)
        self._msgs: dict[int, tuple[object, float]] = {}
        self._mu = threading.Lock()
        self.upload_limit = RateLimiter()                # total upload speed cap; daemon sets .rate from settings

        async def _connect():
            c = tg.make_client(session_str)              # created INSIDE the bridge loop
            await c.connect()
            if not await c.is_user_authorized():
                raise AuthLost("not logged in")
            return c

        self.client = self.run(_connect(), 60)

    # ---------- plumbing ----------
    def run(self, coro, timeout: float = 60):
        """Call from any normal thread. Blocks until done. On timeout the call is CANCELLED."""
        fut = asyncio.run_coroutine_threadsafe(coro, self.loop)
        try:
            return fut.result(timeout)
        except concurrent.futures.TimeoutError:
            fut.cancel()
            raise TimeoutError("telegram call timed out") from None
        except _AUTH_LOST as e:
            raise AuthLost(type(e).__name__) from e

    async def _msg(self, msg_id: int, fresh: bool = False):
        with self._mu:
            hit = self._msgs.get(msg_id)
        if hit and not fresh and time.time() - hit[1] < MSG_TTL:
            return hit[0]
        m = await self.client.get_messages(self.group, ids=msg_id)
        with self._mu:
            if m is None:
                self._msgs.pop(msg_id, None)
            else:
                self._msgs[msg_id] = (m, time.time())
        return m

    # ---------- reading ----------
    async def _read_chunk(self, msg_id: int, index: int) -> bytes:
        for attempt in (1, 2):
            m = await self._msg(msg_id, fresh=(attempt == 2))
            if m is None or m.media is None:
                raise FileNotFoundError(f"message {msg_id} is gone")
            try:
                async for chunk in self.client.iter_download(
                        m.media, offset=index * CHUNK_ENC, request_size=CHUNK_ENC, limit=1,
                        file_size=m.file.size):
                    return bytes(chunk)
                raise EOFError(f"chunk {index} of message {msg_id} is past the end")
            except FileReferenceExpiredError:
                if attempt == 2:
                    raise
                with self._mu:
                    self._msgs.pop(msg_id, None)              # refetch the message, retry once
            except FloodWaitError as e:
                if attempt == 2:
                    raise
                log.warning("flood wait %ss reading chunk", e.seconds)
                await asyncio.sleep(min(e.seconds, 60))

    def read_enc_chunk(self, msg_id: int, index: int) -> bytes:
        """One encrypted 512 KiB chunk (the last one may be shorter)."""
        return self.run(self._read_chunk(msg_id, index), 90)

    def get_message(self, msg_id: int):
        return self.run(self._msg(msg_id), 60)

    # ---------- writing ----------
    async def _open_senders(self, n: int) -> list:
        """Extra TCP connections to our home DC that share the login's auth key (same trick as FastTelethon).
        Measured here: the main connection uploads ~0.2 MB/s, 4 extra connections ~1.7 MB/s. Uses Telethon
        internals (_get_dc/_connection), so any failure just falls back to the main connection."""
        senders = []
        try:
            c = self.client
            dc = await c._get_dc(c.session.dc_id)
            for _ in range(n):
                s = MTProtoSender(c.session.auth_key, loggers=c._log)
                await s.connect(c._connection(dc.ip_address, dc.port, dc.id, loggers=c._log, proxy=c._proxy,
                                              local_addr=c._local_addr))
                senders.append(s)
        except Exception as e:
            log.warning("extra upload connections unavailable (%s); using the main connection", type(e).__name__)
            for s in senders:
                await s.disconnect()
            return []
        return senders

    # ---------- shared pool of extra upload connections ----------
    # Opening 4 connections costs ~1 s (measured), so they are opened once and shared by every upload (all uploads run on
    # this one asyncio loop), and closed after POOL_IDLE_S without uploads. A broken one is dropped and re-opened.
    def _pool(self) -> dict:
        p = self.__dict__.get("_pool_state")
        if p is None:
            p = self.__dict__["_pool_state"] = {"senders": [], "users": 0, "used": 0.0, "rr": 0, "lock": None, "reaper": None}
        return p

    async def _lease(self, n: int, open_new: bool = True) -> list:
        """Up to n extra connections for one upload (may be fewer, or none: then the main connection is used).
        open_new=False: only use connections that are already open (tiny files are not worth opening any)."""
        p = self._pool()
        p["users"] += 1
        p["used"] = time.monotonic()
        if n <= 0:
            return []
        if p["lock"] is None:
            p["lock"] = asyncio.Lock()
        async with p["lock"]:
            p["senders"] = [x for x in p["senders"] if x.is_connected()]
            missing = UPLOAD_CONNECTIONS - len(p["senders"])
            if open_new and missing > 0:
                p["senders"] += await self._open_senders(missing)
                if p["reaper"] is None and p["senders"]:
                    p["reaper"] = asyncio.ensure_future(self._reap_pool())
            pool = list(p["senders"])
        if not pool:
            return []
        start = p["rr"]
        p["rr"] += 1                                        # parallel uploads start on different connections
        return [pool[(start + k) % len(pool)] for k in range(min(n, len(pool)))]

    def _unlease(self) -> None:
        p = self._pool()
        p["users"] = max(0, p["users"] - 1)
        p["used"] = time.monotonic()

    async def _reap_pool(self) -> None:
        p = self._pool()
        try:
            while True:
                await asyncio.sleep(POOL_CHECK_S)
                if p["users"] == 0 and time.monotonic() - p["used"] > POOL_IDLE_S and p["senders"]:
                    old, p["senders"] = p["senders"], []
                    for x in old:
                        try:
                            await x.disconnect()
                        except Exception:
                            pass
                    log.info("closed %s idle upload connections", len(old))
                    p["reaper"] = None
                    return
        except asyncio.CancelledError:
            p["reaper"] = None

    async def _upload_parts(self, path, name, progress_cb=None, connections: int = UPLOAD_CONNECTIONS,
                            per_conn: int = UPLOAD_PER_CONN, offset: int = 0, length: int | None = None):
        """Upload 512 KiB parts CONCURRENTLY and return an InputFile/InputFileBig handle.

        `path` is a file that is already encrypted (bytes [offset, offset+length)), or an upsource object such as
        EncryptingSource, which makes each part just before it is sent. At most connections*per_conn parts are in
        flight (and in memory). A part that fails on an extra connection is retried on the main connection.
        """
        src = path if hasattr(path, "part") else FileRangeSource(path, offset, length)
        size = src.size
        if size <= 0:
            raise ValueError("refusing to upload an empty file")      # Telegram rejects them (FilePartsInvalid)
        parts = -(-size // PART)
        big = size > BIG_FILE
        fid = int.from_bytes(os.urandom(8), "big", signed=True)
        md5 = hashlib.md5()
        senders = await self._lease(connections, open_new=parts > 3)
        sem = asyncio.Semaphore(max(1, len(senders)) * per_conn if senders else per_conn * 2)
        sent = 0

        async def send(i: int, data: bytes):
            nonlocal sent
            try:
                req_cls = (lambda: SaveBigFilePartRequest(fid, i, parts, data)) if big \
                    else (lambda: SaveFilePartRequest(fid, i, data))
                for attempt in range(4):
                    try:
                        if senders and attempt == 0:
                            ok = await senders[i % len(senders)].send(req_cls())
                        else:
                            ok = await self.client(req_cls())
                        if not ok:
                            raise RuntimeError("Telegram rejected a file part")
                        break
                    except FloodWaitError as e:
                        log.warning("flood wait %ss uploading part %s", e.seconds, i)
                        await asyncio.sleep(min(e.seconds, 60))
                    except (ConnectionError, asyncio.TimeoutError, TimeoutError, OSError):
                        if attempt == 3:
                            raise
                        await asyncio.sleep(0.5 + attempt)
                else:
                    raise RuntimeError("upload part failed after retries")
                sent += len(data)
                if progress_cb:
                    progress_cb(sent, size)
            finally:
                sem.release()

        tasks: list[asyncio.Task] = []
        try:
            with src:
                for i in range(parts):
                    await sem.acquire()                                  # bounds memory: in-flight x 512 KiB
                    data = src.part(i)
                    await self.upload_limit.acquire(len(data))       # user's upload speed limit (0 = none)
                    if not big:
                        md5.update(data)
                    tasks.append(asyncio.ensure_future(send(i, data)))
                    for t in tasks:                                      # fail fast
                        if t.done() and not t.cancelled() and t.exception():
                            raise t.exception()
            await asyncio.gather(*tasks)
        except BaseException:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise
        finally:
            self._unlease()                                       # connections stay open for the next upload
        return InputFileBig(fid, parts, name) if big else InputFile(fid, parts, name, md5.hexdigest())

    def upload(self, enc_path, file_uid: bytes, size_bytes: int, progress_cb=None, connections: int | None = None) -> int:
        """Upload an already-encrypted file as a document named <uid>.bin with an empty caption. Returns msg id.
        `connections` = extra TCP connections for this upload (fewer when several small files upload at once)."""
        return self.upload_named(enc_path, file_uid.hex() + ".bin", "", size_bytes, progress_cb, connections)

    def upload_source(self, src, name: str, progress_cb=None, connections: int | None = None) -> int:
        """Upload an upsource (e.g. EncryptingSource: encrypted while sending) as a document `name`, empty caption.
        Used for every drive file: a whole small file, or one Telegram upload ("part") of a big one. Returns msg id."""
        async def _up():
            handle = await self._upload_parts(src, name, progress_cb,
                                              connections=UPLOAD_CONNECTIONS if connections is None else connections)
            m = await self.client.send_file(self.group, handle, force_document=True, caption="",
                                            attributes=[DocumentAttributeFilename(name)])
            return m.id
        return self.run(_up(), max(300, src.size / 200_000))

    def upload_range(self, enc_path, offset: int, length: int, name: str, progress_cb=None) -> int:
        """Upload bytes [offset, offset+length) of an encrypted file as its own document (one part of a big file)."""
        async def _up():
            handle = await self._upload_parts(enc_path, name, progress_cb, offset=offset, length=length)
            m = await self.client.send_file(self.group, handle, force_document=True, caption="",
                                            attributes=[DocumentAttributeFilename(name)])
            return m.id
        return self.run(_up(), max(300, length / 200_000))

    def upload_named(self, path, name: str, caption: str, size_bytes: int, progress_cb=None,
                     connections: int | None = None) -> int:
        """Same, but with an explicit file name and caption (used for the encrypted drive.db backups)."""
        async def _up():
            handle = await self._upload_parts(path, name, progress_cb,
                                              connections=UPLOAD_CONNECTIONS if connections is None else connections)
            m = await self.client.send_file(self.group, handle, force_document=True, caption=caption,
                                            attributes=[DocumentAttributeFilename(name)])
            return m.id
        return self.run(_up(), max(300, size_bytes / 200_000))

    def prune_backups(self, keep: int = 5) -> int:
        """Delete all but the newest `keep` encrypted index backups (the only automatic Telegram deletion allowed)."""
        from . import backup
        return self.run(backup.prune(self.client, self.group, keep), 120)

    def delete(self, msg_ids: list[int]) -> None:
        if not msg_ids:
            return
        self.run(self.client.delete_messages(self.group, list(msg_ids)), 60)
        with self._mu:
            for i in msg_ids:
                self._msgs.pop(i, None)

    def close(self) -> None:
        async def d():                                       # Telethon's disconnect() is not a plain coroutine
            for x in self._pool()["senders"]:
                try:
                    await x.disconnect()
                except Exception:
                    pass
            await self.client.disconnect()
        try:
            self.run(d(), 15)
        except Exception:
            log.warning("disconnect failed", exc_info=True)
        self.loop.call_soon_threadsafe(self.loop.stop)

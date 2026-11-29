"""Encrypt + upload queue.

UPLOAD RULE (Phase 0c): a file is uploaded only when it has NO open write handles AND no write/truncate/close for
`quiet` seconds (default 5) and its size is > 0. `release` alone is never a signal (Finder releases the empty file
right after creating it).

RACE PROTECTION: every write/truncate bumps `generation` and holds the node lock. After the upload, the commit is
one atomic UPDATE ... WHERE generation=<what we started with>. If the file changed meanwhile, the just-uploaded
message (ours, never referenced) is deleted, the staging file is kept, and the file is queued again.
"""
import logging
import os
import threading
import time

from . import config, crypto
from .upload_errors import MISSING, explain, is_transient
from .upsource import EncryptingSource, FileChanged

log = logging.getLogger("uploader")
MAX_TRIES = 5
RETRY_AFTER = 30.0
NET_RETRY_MAX = 600.0          # no internet / Telegram busy: retry forever, pausing 30 s, 60 s, ... up to 10 min


class NodeLocks:
    def __init__(self):
        self._mu = threading.Lock()
        self._locks: dict[int, threading.RLock] = {}

    def get(self, node_id: int) -> threading.RLock:
        with self._mu:
            return self._locks.setdefault(node_id, threading.RLock())


class WriteTracker:
    """Shared by fs.py (writers) and the uploader: open write handles, last activity, per-file locks."""

    def __init__(self):
        self.locks = NodeLocks()
        self._mu = threading.Lock()
        self._writers: dict[int, int] = {}
        self._last: dict[int, float] = {}
        self._complete: set[int] = set()        # handed over whole (native drive copy): no need to wait for quiet
        self.on_complete = None                 # called after a whole file arrives (the uploader wakes up)

    def open_writer(self, node_id: int) -> None:
        with self._mu:
            self._complete.discard(node_id)
            self._writers[node_id] = self._writers.get(node_id, 0) + 1
            self._last[node_id] = time.time()

    def close_writer(self, node_id: int) -> None:
        with self._mu:
            self._complete.discard(node_id)
            self._writers[node_id] = max(0, self._writers.get(node_id, 0) - 1)
            self._last[node_id] = time.time()

    def touch(self, node_id: int, complete: bool = False) -> None:
        """Something wrote to the file. complete=True: the WHOLE new content arrived in one go (the native drive's
        put_commit), so it may upload at once instead of after the quiet wait that piecewise FUSE writes need."""
        with self._mu:
            self._last[node_id] = time.time()
            if complete:
                self._complete.add(node_id)
            else:
                self._complete.discard(node_id)
        if complete and self.on_complete:
            self.on_complete()

    def has_writers(self, node_id: int) -> bool:
        with self._mu:
            return self._writers.get(node_id, 0) > 0

    def is_quiet(self, node_id: int, secs: float) -> bool:
        with self._mu:
            if self._writers.get(node_id, 0):
                return False
            return node_id in self._complete or time.time() - self._last.get(node_id, 0) >= secs


class Uploader(threading.Thread):
    def __init__(self, meta, bridge, master_key: bytes, tracker: WriteTracker, staging_dir, quiet: float = 5.0,
                 poll: float = 1.0, on_change=None, pause_path=None, retry_path=None, on_problem=None):
        super().__init__(daemon=True, name="uploader")
        self.meta, self.bridge, self._master, self.tracker = meta, bridge, master_key, tracker
        self.staging_dir, self.quiet, self.poll, self.on_change = staging_dir, quiet, poll, on_change
        self.pause_path = pause_path                         # a file whose existence pauses all uploads
        self._stop_ev = threading.Event()
        self._wake = threading.Event()                       # set when new work arrives: the loop looks at once
        self._mu = threading.Lock()
        self._active: dict[int, bool] = {}                   # node id -> True if it is a big file (uploads alone)
        self.progress: dict[int, dict] = {}                  # node id -> {name, sent, total}
        self._fail: dict[int, tuple[int, float]] = {}        # node id -> (tries, next attempt time)
        self.stuck: dict[int, str] = {}                      # node id -> why it can't upload (plain words); shown to the user
        self._stuck_gen: dict[int, int] = {}                 # node id -> generation that failed (new content = try again)
        self.retry_path = retry_path                         # a file the menu bar creates for "try again now"
        self.on_problem = on_problem                         # called with a node id when it starts or stops being a problem

    # ---------- control ----------
    def stop(self) -> None:
        self._stop_ev.set()
        self._wake.set()

    def wake(self) -> None:
        """New work (a whole file arrived, an upload finished): look now instead of at the next poll."""
        self._wake.set()

    def cleanup_temp(self) -> int:
        """Delete leftover encrypted temp files from an upload that was killed mid-way (they are only ever
        temporary; the plaintext staging file is what survives and gets re-encrypted)."""
        n = 0
        keep = {os.path.basename(r["enc_path"]) for r in self.meta.inflight_all()}   # half-uploaded big files resume
        for f in os.listdir(self.staging_dir):
            if f.endswith(".enc") and f not in keep:
                try:
                    os.unlink(os.path.join(self.staging_dir, f))
                    n += 1
                except OSError:
                    pass
        return n

    def run(self) -> None:
        self.meta.requeue_uploading()                        # survive a crash/restart mid-upload
        self.drop_dead_inflight()
        if self.cleanup_temp():
            log.info("removed leftover temporary files from an interrupted upload")
        while not self._stop_ev.is_set():
            try:
                if self.retry_path and os.path.exists(self.retry_path):
                    self._remove(self.retry_path)
                    log.info("try again now: retrying %s files", len(self.stuck))
                    self.retry_all()
                started = self.dispatch()
            except Exception:
                log.exception("uploader loop error")
                started = 0
            with self._mu:
                busy = bool(self._active)
            if not started:
                self._wake.wait(0.25 if busy else self.poll)
                self._wake.clear()

    def retry_all(self) -> None:
        """Forget every failure and back-off: everything is tried again at once ("try again now" in the menu bar)."""
        ids = list(self.stuck)
        self.stuck.clear(); self._stuck_gen.clear(); self._fail.clear()
        for nid in ids:
            self._problem(nid)

    def problems(self) -> list[dict]:
        """Files that can't upload, for the menu bar: id, name, reason. Files deleted meanwhile are dropped."""
        out = []
        for nid, why in list(self.stuck.items()):
            n = self.meta.get(nid)
            if n is None or n.get("deleted_at") is not None:
                self._clear_stuck(nid)
                continue
            out.append(dict(id=nid, name=n["name"], error=why))
        return out

    def _set_stuck(self, nid: int, gen, why: str) -> None:
        new = self.stuck.get(nid) != why
        self.stuck[nid] = why
        self._stuck_gen[nid] = gen
        if new:
            self._problem(nid)

    def _clear_stuck(self, nid: int) -> None:
        if self.stuck.pop(nid, None) is not None:
            self._stuck_gen.pop(nid, None)
            self._problem(nid)

    def _problem(self, nid: int) -> None:
        if self.on_problem:
            try:
                self.on_problem(nid)
            except Exception:
                log.exception("on_problem failed")

    def _failed(self, nid: int, name: str, gen, e: Exception) -> None:
        """Book-keeping after a failed try. Internet trouble: retried forever, never a problem. Anything else: a problem
        after MAX_TRIES tries (and again as soon as the file gets new content, or on "try again now")."""
        if isinstance(e, FileChanged):                   # being written to: it uploads once it is quiet again
            log.info("%s changed while uploading; it will upload again when it's quiet", name)
            self._fail.pop(nid, None)
            return
        tries = self._fail.get(nid, (0, 0))[0] + 1
        if is_transient(e):
            wait = min(NET_RETRY_MAX, RETRY_AFTER * 2 ** min(tries - 1, 10))
            log.warning("upload of %s waiting for the connection (try %s, next in %.0f s): %s %s",
                        name, tries, wait, type(e).__name__, e)
            self._fail[nid] = (tries, time.time() + wait)
            return
        log.error("upload of %s failed (try %s/%s): %s %s", name, tries, MAX_TRIES, type(e).__name__, e)
        self._fail[nid] = (tries, time.time() + RETRY_AFTER)
        if tries >= MAX_TRIES:
            self._set_stuck(nid, gen, explain(e))

    def paused(self) -> bool:
        return bool(self.pause_path) and os.path.exists(self.pause_path)

    def queued(self) -> int:
        return len([n for n in self.meta.pending_uploads() if n["id"] not in self.stuck])

    def status(self) -> list[dict]:
        out = []
        for nid, p in list(self.progress.items()):
            out.append(dict(name=p["name"], percent=int(100 * p["sent"] / max(1, p["total"]))))
        return out

    # ---------- picking work ----------
    def _finalize_empties(self) -> None:
        for n in self.meta.pending_empty():
            if self.tracker.is_quiet(n["id"], self.quiet):
                with self.tracker.locks.get(n["id"]):
                    ok, _ = self.meta.finalize_empty(n["id"], n["generation"])
                if ok:
                    self._remove(n.get("staging"))
                    self._changed()

    def _ready(self):
        """Files that may upload now: written to and quiet, not given up on, not backing off, not already uploading."""
        now = time.time()
        with self._mu:
            active = set(self._active)
        for n in self.meta.pending_uploads():
            nid = n["id"]
            if nid in self.stuck and self._stuck_gen.get(nid) != n["generation"]:
                self._clear_stuck(nid)                       # new content (copied in again): try again
                self._fail.pop(nid, None)
            if not n.get("staging"):
                continue                                     # just created; its copy is being attached right now
            if nid in active or nid in self.stuck or not self.tracker.is_quiet(nid, self.quiet):
                continue
            if self._fail.get(nid, (0, 0))[1] > now:
                continue
            yield n

    @staticmethod
    def _is_big(n: dict) -> bool:
        return crypto.enc_size(n["size"]) > config.SMALL_FILE_ENC_MAX

    def _upload_node(self, n: dict, connections=None) -> None:
        """Upload one file (small: one message; bigger than one Telegram upload: several parts)."""
        nid = n["id"]
        try:
            if crypto.enc_size(n["size"]) > config.PART_BYTES:
                self._upload_multi(n)
            else:
                self._upload(n, connections)
        finally:
            with self._mu:
                self._active.pop(nid, None)
            self.wake()                                      # a slot is free: start the next file now

    def run_once(self) -> bool:
        """Upload at most one ready file, here and now. Returns True if something was done. (The daemon uses dispatch();
        this stays for tests and one-off use.)"""
        if self.paused():                                    # files stay safely staged on this Mac until resumed
            return False
        self._finalize_empties()
        for n in self._ready():
            with self._mu:
                self._active[n["id"]] = self._is_big(n)
            self._upload_node(n)
            return True
        return False

    def dispatch(self) -> int:
        """Start every upload that may start now, each on its own thread. Returns how many were started.
        - up to UPLOAD_PARALLEL_FILES small files at once (they are latency-bound: running several is what makes
          hundreds of small files fast);
        - one big file at a time (it already fills the line), and small files keep going next to it
          (SMALL_BESIDE_BIG at most), so a new small file is up in seconds instead of waiting for a long upload;
        - a file uploading alone gets all extra connections, a small one sharing the line gets one."""
        if self.paused():
            return 0
        self._finalize_empties()
        started = 0
        for n in self._ready():
            big = self._is_big(n)
            with self._mu:
                big_busy = any(self._active.values())
                small_busy = sum(1 for b in self._active.values() if not b)
                if big:
                    if big_busy:
                        continue                             # one big file at a time; small ones behind it may still go
                else:
                    cap = config.SMALL_BESIDE_BIG if big_busy else config.UPLOAD_PARALLEL_FILES
                    if small_busy >= cap:
                        continue
                alone = not self._active
                self._active[n["id"]] = big
            conns = None if (big or alone) else max(1, config.UPLOAD_CONNECTIONS // config.UPLOAD_PARALLEL_FILES)
            threading.Thread(target=self._upload_node, args=(n, conns), daemon=True,
                             name=f"upload-{n['id']}").start()
            started += 1
        return started

    # ---------- the upload ----------
    def _upload(self, node: dict, connections=None) -> None:
        nid, name = node["id"], node["name"]
        staging = node["staging"]
        if not staging or not os.path.exists(staging):
            self._set_stuck(nid, node["generation"], MISSING)
            log.error("%s: staging file missing, not uploading", name)
            return
        gen = node["generation"]
        uid, key = crypto.new_uid(), crypto.new_key()
        msg_id = None
        try:
            self.meta.update(nid, state="uploading")
            size = node["size"]
            src = EncryptingSource(staging, key, uid, size)          # encrypted part by part while it is sent
            self.progress[nid] = dict(name=name, sent=0, total=src.size)

            def cb(sent, tot):
                self.progress[nid]["sent"] = sent
            kw = {} if connections is None else {"connections": connections}
            msg_id = self.bridge.upload_source(src, f"{uid.hex()}.bin", cb, **kw)
            with self.tracker.locks.get(nid):                # same lock fs.write holds: no write can slip in
                changed = self.tracker.has_writers(nid)
                ok = False
                if not changed:
                    ok, old = self.meta.commit_upload(nid, gen, msg_id, uid, crypto.wrap(self._master, key, uid))
                if ok:
                    self._remove(staging)
                    self._fail.pop(nid, None)
                    self._clear_stuck(nid)
                    log.info("uploaded %s (%.1f MB, message %s)", name, size / 1e6, msg_id)
                    msg_id = None                            # keep it
                else:
                    log.info("%s changed during upload; discarding the upload and trying again later", name)
                    if self.meta.get(nid) and self.meta.get(nid)["state"] == "uploading":
                        self.meta.update(nid, state="staged")
            self._changed()
        except Exception as e:
            self._failed(nid, name, gen, e)
            try:
                cur = self.meta.get(nid)
                if cur and cur["state"] == "uploading":
                    self.meta.update(nid, state="staged")
            except Exception:
                pass
        finally:
            self.progress.pop(nid, None)
            if msg_id is not None:                           # uploaded but not committed: nobody references it
                try:
                    self.bridge.delete([msg_id])
                except Exception:
                    log.warning("could not delete the discarded upload (message %s)", msg_id)

    # ---------- big files: several Telegram uploads ("parts"), resumable ----------
    def drop_dead_inflight(self) -> None:
        """In-flight uploads of files that were deleted meanwhile: delete their uploaded parts and temp file."""
        for r in self.meta.inflight_all():
            node = self.meta.get(r["node_id"])
            if node is None or node.get("deleted_at") is not None:
                self._abandon_inflight(r)

    def _abandon_inflight(self, row) -> None:
        ids = [p[0] for p in row["parts"]]
        if ids:
            try:
                self.bridge.delete(ids)
            except Exception:
                log.warning("could not delete %s abandoned parts; they stay listed for the next try", len(ids))
                return
        self._remove(row["enc_path"])
        self.meta.inflight_delete(row["node_id"])

    def _upload_multi(self, node: dict) -> None:
        nid, name, gen = node["id"], node["name"], node["generation"]
        staging = node["staging"]
        if not staging or not os.path.exists(staging):
            self._set_stuck(nid, gen, MISSING)
            log.error("%s: staging file missing, not uploading", name)
            return
        try:
            row = self.meta.inflight_get(nid)
            if row and (row["generation"] != gen or row["enc_size"] != crypto.enc_size(node["size"])):
                log.info("%s changed since its upload started; starting over", name)
                self._abandon_inflight(row)
                row = None
            self.meta.update(nid, state="uploading")
            if row:                                          # resume: same key, so later parts are made again from the plain file
                uid, wrapped, enc_size = row["file_uid"], row["key_wrapped"], row["enc_size"]
                key = crypto.unwrap(self._master, wrapped, uid)
                self._remove(row["enc_path"])                # an encrypted copy left by an older version: not needed any more
                done = list(row["parts"])
                log.info("resuming %s from part %s", name, len(done) + 1)
            else:
                uid, key = crypto.new_uid(), crypto.new_key()
                wrapped = crypto.wrap(self._master, key, uid)
                enc_size = crypto.enc_size(node["size"])
                self.meta.inflight_put(nid, gen, uid, wrapped, "", enc_size)    # no encrypted copy on disk any more
                done = []
            n = -(-enc_size // config.CHUNK_ENC)
            plan = [(f, min(config.PART_CHUNKS, n - f)) for f in range(0, n, config.PART_CHUNKS)]
            base = sum(c for _, _, c in done) * config.CHUNK_ENC
            self.progress[nid] = dict(name=name, sent=base, total=enc_size)
            for idx in range(len(done), len(plan)):
                if self._stop_ev.is_set():
                    return                                   # shutting down: the inflight row resumes next start
                first, cnt = plan[idx]
                off = first * config.CHUNK_ENC
                length = min(enc_size, (first + cnt) * config.CHUNK_ENC) - off

                def cb(sent, tot, _base=off):
                    self.progress[nid]["sent"] = _base + sent
                src = EncryptingSource(staging, key, uid, node["size"], first, cnt)
                assert src.size == length, "part plan and encryption disagree"
                msg = self.bridge.upload_source(src, f"{uid.hex()}.p{idx}.bin", cb)
                self.meta.inflight_add_part(nid, msg, first, cnt)        # recorded at once: a crash can't lose it
                done.append((msg, first, cnt))
            with self.tracker.locks.get(nid):
                changed = self.tracker.has_writers(nid)
                ok = False
                if not changed:
                    ok, _old = self.meta.commit_upload_parts(nid, gen, done, uid, wrapped)
            if ok:
                self._remove(staging)
                self._fail.pop(nid, None)
                self._clear_stuck(nid)
                log.info("uploaded %s (%.1f MB, %s parts)", name, node["size"] / 1e6, len(done))
            else:
                log.info("%s changed during upload; discarding the parts and trying again later", name)
                r = self.meta.inflight_get(nid)
                if r:
                    self._abandon_inflight(r)
                cur = self.meta.get(nid)
                if cur and cur["state"] == "uploading":
                    self.meta.update(nid, state="staged")
            self._changed()
        except Exception as e:                               # keep the inflight row: the next try resumes
            self._failed(nid, name, gen, e)
            try:
                cur = self.meta.get(nid)
                if cur and cur["state"] == "uploading":
                    self.meta.update(nid, state="staged")
            except Exception:
                pass
        finally:
            self.progress.pop(nid, None)

    @staticmethod
    def _remove(path) -> None:
        if path:
            try:
                os.unlink(path)
            except OSError:
                pass

    def _changed(self) -> None:
        if self.on_change:
            try:
                self.on_change()
            except Exception:
                log.exception("on_change failed")

"""'Verify my backup' (settings button): prove, with real Telegram, that this drive could be restored on a new Mac.

What a restore needs and what this checks, in order:
 1. the backup is up to date      -> if the folder database changed since the last backup, back up now first
 2. the backup exists in Telegram -> find the newest "#tgdrive-db" message
 3. it opens with YOUR key        -> download + decrypt it with the master key (the same key your recovery key spells out;
                                     the recovery-key text is round-tripped too)
 4. it is complete                -> its file/folder count matches this Mac
 5. the files themselves are there -> read the start of a few random files back FROM TELEGRAM, using the wrapped keys stored
                                     IN THE BACKUP (not this Mac's copy), and decrypt them
Nothing is changed or deleted. Like the purger, the settings window drops a request file; this thread (inside the daemon, the only
process with the Telegram session) does the work and writes a result file.
"""
import json
import logging
import os
import random
import tempfile
import threading
import time

from . import backup, crypto
from .meta import Meta

log = logging.getLogger("verifier")
SAMPLE_FILES = 5
SAMPLE_BYTES = 64 * 1024


class Verifier(threading.Thread):
    def __init__(self, meta, bridge, cache, master_key: bytes, backuper, request_path, result_path, poll: float = 2.0):
        super().__init__(daemon=True, name="verifier")
        self.meta, self.bridge, self.cache, self._master, self.backuper = meta, bridge, cache, master_key, backuper
        self.request_path, self.result_path, self.poll = str(request_path), str(result_path), poll
        self._stop_ev = threading.Event()

    def stop(self) -> None:
        self._stop_ev.set()

    def run(self) -> None:
        while not self._stop_ev.is_set():
            try:
                self.tick()
            except Exception:
                log.exception("verify loop error")
            self._stop_ev.wait(self.poll)

    def tick(self) -> bool:
        try:
            with open(self.request_path) as f:
                req = json.load(f)
        except FileNotFoundError:
            return False
        except ValueError:
            req = {}
        try:
            os.unlink(self.request_path)
        except FileNotFoundError:
            pass
        self._write({"id": req.get("id", ""), "done": False, "step": "starting"})
        result = self.verify(req.get("id", ""))
        self._write(result)
        return True

    def _write(self, obj: dict) -> None:
        tmp = self.result_path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(obj, f)
        os.replace(tmp, self.result_path)

    def _step(self, rid: str, step: str) -> None:
        self._write({"id": rid, "done": False, "step": step})

    def verify(self, rid: str = "") -> dict:
        r = self._verify_once(rid)
        if not r.get("ok") and r.get("files_here", 0) > r.get("files_in_backup", 0) and self.backuper is not None:
            self._step(rid, "the backup was behind - making a fresh one")              # changes landed after the last backup
            if self.backuper.backup_now():
                r = self._verify_once(rid)
        return r

    def _verify_once(self, rid: str = "") -> dict:
        out = {"id": rid, "done": True, "ok": False, "error": ""}
        tmp_db = None
        try:
            # 1. up to date
            self._step(rid, "making a fresh backup")
            if self.backuper is not None and self.backuper.dirty() and not self.backuper.backup_now():
                return {**out, "error": "couldn't make a fresh backup (no connection?). try again in a minute."}
            # 2. exists
            self._step(rid, "finding the backup in telegram")
            msg = self.bridge.run(backup.find_latest(self.bridge.client, self.bridge.group), 60)
            if msg is None:
                return {**out, "error": "no backup found in your telegram storage group."}
            out["backup_age_s"] = max(0, int(time.time() - msg.date.timestamp()))
            # 3. opens with your key (and the recovery key text spells the same key)
            self._step(rid, "downloading and decrypting it")
            if crypto.from_recovery(crypto.to_recovery(self._master)) != self._master:
                return {**out, "error": "your recovery key does not match this drive's key."}
            fd, tmp_db = tempfile.mkstemp(suffix=".db")
            os.close(fd)
            try:
                self.bridge.run(backup.download_and_decrypt(self.bridge.client, self.bridge.group, self._master, msg, tmp_db), 300)
            except crypto.InvalidTag:
                return {**out, "error": "the backup does not open with your key."}
            snap = Meta(tmp_db)
            try:
                # 4. complete
                live = lambda m: m._one("SELECT COUNT(*) AS n FROM nodes WHERE deleted_at IS NULL AND is_dir=0")["n"]
                out["files_in_backup"], out["files_here"] = live(snap), live(self.meta)
                rows = snap._all("SELECT * FROM nodes WHERE deleted_at IS NULL AND is_dir=0 AND state='uploaded' AND size>0 "
                                 "AND msg_id IS NOT NULL")
                # 5. the files are really there, readable with the keys stored IN THE BACKUP
                self._step(rid, "reading a few files back from telegram")
                sample = random.sample(rows, min(SAMPLE_FILES, len(rows)))
                good = 0
                for r in sample:
                    key = crypto.unwrap(self._master, r["key_wrapped"], r["file_uid"]) if r["key_wrapped"] else None
                    data = self.cache.read(r, key, 0, min(SAMPLE_BYTES, r["size"]))
                    good += len(data) == min(SAMPLE_BYTES, r["size"])
                out["sampled"], out["sample_ok"] = len(sample), good
            finally:
                snap.close()
            if good != len(sample):
                return {**out, "error": f"{len(sample) - good} of {len(sample)} test files could not be read back."}
            missing = out["files_here"] - out["files_in_backup"]
            if missing > 0:
                return {**out, "error": f"the backup is missing {missing} file(s) that are on this mac. try again in a minute."}
            return {**out, "ok": True}
        except Exception as e:
            log.exception("verify failed")
            return {**out, "error": f"verification failed ({type(e).__name__}). check your connection and try again."}
        finally:
            if tmp_db:
                for p in (tmp_db, tmp_db + "-wal", tmp_db + "-shm"):
                    try:
                        os.unlink(p)
                    except OSError:
                        pass

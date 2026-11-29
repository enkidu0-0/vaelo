"""Automatic encrypted backup of the folder database.

Why it matters: Telegram holds the file bytes, but the folder tree (names, which message is which file, wrapped keys)
lives in drive.db on this Mac. Without a backup, "restore my drive" on a new Mac finds nothing.

Schedule: back up when the database changed AND nothing changed for `quiet` seconds (default 120) AND the last backup is at
least `min_interval` seconds old (default 600); also once at clean shutdown if something changed; a brand-new drive with
files but no backup yet is backed up soon. Backups are encrypted with the master key (same chunk format as files), uploaded
as `db-<uid>.bin` with caption "#tgdrive-db v1 <uid>", and only the newest `keep` (5) are kept.
"""
import json
import logging
import os
import tempfile
import threading
import time
from pathlib import Path

from . import backup, crypto, paths

log = logging.getLogger("backuper")
RETRY_AFTER = 60.0


class Backuper(threading.Thread):
    def __init__(self, meta, bridge, master_key: bytes, *, quiet: float = 120, min_interval: float = 600,
                 poll: float = 10, keep: int = 5, first_after: float = 30, clock=time.time, state_path=None):
        super().__init__(daemon=True, name="backuper")
        self.meta, self.bridge, self._master = meta, bridge, master_key
        self.quiet, self.min_interval, self.poll, self.keep, self.first_after, self._now = quiet, min_interval, poll, keep, first_after, clock
        self._stop_ev = threading.Event()
        self._mu = threading.Lock()                          # one backup at a time
        self._born = clock()                                   # NOT `_started`: that is a threading.Thread internal
        self._seen = meta.change_token()
        self._last_change = clock()
        self._backed_up_token = None                         # token of the database state that is safely backed up
        self._retry_at = 0.0
        self.error = ""
        # last-backup state lives in a small file, NOT in the database (writing it there would make the database look changed again)
        self.state_path = state_path or paths.APP_SUPPORT / "last_backup.json"
        self._load_last()
        # Restarted after an earlier backup: the state is clean ONLY if the database's change number is still the one that
        # was backed up (found by "verify backup": changes made after the last backup and before a restart were never backed up).
        if self.last_time and self.last_seq is not None and meta.change_seq() == self.last_seq:
            self._backed_up_token = meta.change_token()

    # ---------- state ----------
    def _load_last(self) -> None:
        try:
            last = json.loads(Path(self.state_path).read_text())
        except (OSError, ValueError):
            last = {}
        self.last_time = float(last.get("t", 0))
        self.last_msg = last.get("msg_id")
        self.last_seq = last.get("seq")                      # the database's change number at that backup (None = older state file)

    def last_backup(self) -> dict | None:
        return {"t": self.last_time, "msg_id": self.last_msg} if self.last_time else None

    def dirty(self) -> bool:
        """Something changed since the last backup (an empty, never-backed-up drive needs none)."""
        if self.meta.change_token() == self._backed_up_token:
            return False
        return self.last_time != 0 or self.meta.node_count() > 0

    # ---------- the loop ----------
    def stop(self) -> None:
        self._stop_ev.set()

    def run(self) -> None:
        while not self._stop_ev.is_set():
            try:
                self.tick()
            except Exception:
                log.exception("backup loop error")
            self._stop_ev.wait(self.poll)

    def tick(self) -> bool:
        """One scheduling decision. Returns True if a backup was made."""
        now = self._now()
        token = self.meta.change_token()
        if token != self._seen:
            self._seen, self._last_change = token, now
        if now < self._retry_at or not self.dirty():
            return False
        if self.last_time == 0:                              # nothing ever backed up: do it soon, not after the full quiet time
            ready = now - self._born >= self.first_after
        else:
            ready = now - self._last_change >= self.quiet and now - self.last_time >= self.min_interval
        return self.backup_now() if ready else False

    def final(self) -> bool:
        """Clean shutdown: if anything changed since the last backup, back up now (best effort)."""
        if self.meta.change_token() != self._backed_up_token and (self.last_time or self.meta.node_count()):
            return self.backup_now()
        return False

    # ---------- the backup ----------
    def backup_now(self) -> bool:
        if not self._mu.acquire(blocking=False):
            return False
        snap = enc = None
        try:
            token, seq = self.meta.change_token(), self.meta.change_seq()
            fd, snap = tempfile.mkstemp(suffix=".db"); os.close(fd)
            fd, enc = tempfile.mkstemp(suffix=".dbenc"); os.close(fd)
            self.meta.backup_to(snap)                        # consistent snapshot, safe while the drive is running
            uid = crypto.new_uid()
            crypto.encrypt_file(snap, enc, self._master, uid)
            msg_id = self.bridge.upload_named(enc, f"db-{uid.hex()}.bin", f"{backup.HEADER} {uid.hex()}", os.path.getsize(enc))
            self._backed_up_token, self.last_time, self.last_msg, self.error = token, self._now(), msg_id, ""
            tmp = f"{self.state_path}.tmp"
            self.last_seq = seq
            Path(tmp).write_text(json.dumps({"t": self.last_time, "msg_id": msg_id, "seq": seq}))
            os.replace(tmp, self.state_path)
            try:
                self.bridge.prune_backups(self.keep)
            except Exception:
                log.warning("could not prune old backups", exc_info=True)       # harmless: we just keep a few more
            log.info("index backed up (message %s)", msg_id)
            return True
        except Exception as e:
            self.error = f"{type(e).__name__}"
            self._retry_at = self._now() + RETRY_AFTER
            log.exception("backup failed; will retry in %ss", int(RETRY_AFTER))
            return False
        finally:
            for f in (snap, enc):
                if f:
                    try:
                        os.unlink(f)
                    except OSError:
                        pass
            self._mu.release()

import json
import os
import tempfile
from pathlib import Path

import pytest

from tgdrive import backup, crypto
from tgdrive.backuper import Backuper, RETRY_AFTER
from tgdrive.meta import Meta, ROOT_ID


class Clock:
    def __init__(self): self.t = 1000.0
    def __call__(self): return self.t
    def advance(self, s): self.t += s


class FakeBridge:
    def __init__(self): self.uploads, self.pruned, self.fail, self.prune_fail = [], [], 0, False
    def upload_named(self, path, name, caption, size):
        if self.fail:
            self.fail -= 1; raise ConnectionError("injected")
        self.uploads.append(dict(name=name, caption=caption, blob=Path(path).read_bytes())); return 500 + len(self.uploads)
    def prune_backups(self, keep):
        if self.prune_fail: raise TimeoutError("prune")
        self.pruned.append(keep)


@pytest.fixture
def env(tmp_path):
    clk, master = Clock(), crypto.new_key()
    meta, bridge = Meta(tmp_path / "d.db"), FakeBridge()
    b = Backuper(meta, bridge, master, clock=clk, state_path=tmp_path / 'last_backup.json')
    return SimpleEnv(b, meta, bridge, clk, master, tmp_path)


class SimpleEnv:
    def __init__(s, b, meta, bridge, clk, master, tmp): s.b, s.meta, s.bridge, s.clk, s.master, s.tmp = b, meta, bridge, clk, master, tmp
    def add(s, name="f"): return s.meta.create(ROOT_ID, name, False, size=1)


def decrypt_latest(e):
    up = e.bridge.uploads[-1]
    uid = bytes.fromhex(up["caption"].split()[2])
    enc, out = e.tmp / "e.bin", e.tmp / "out.db"; enc.write_bytes(up["blob"]); crypto.decrypt_file(enc, out, e.master, uid)
    return out


def test_an_empty_never_backed_up_drive_needs_no_backup(env):
    env.clk.advance(100000)
    assert env.b.tick() is False and env.bridge.uploads == [] and env.b.final() is False


def test_first_backup_comes_soon_after_the_first_file_and_is_restorable(env):
    env.add("secret-name.txt")
    env.clk.advance(10); assert env.b.tick() is False                         # too early (first_after = 30 s)
    env.clk.advance(25); assert env.b.tick() is True
    up = env.bridge.uploads[0]
    assert up["name"].startswith("db-") and up["name"].endswith(".bin") and up["caption"].startswith(backup.HEADER + " ")
    assert b"secret-name" not in up["blob"]                                    # what Telegram holds is ciphertext
    restored = Meta(decrypt_latest(env)); assert restored.lookup("/secret-name.txt") is not None
    assert json.loads((env.tmp / 'last_backup.json').read_text())["msg_id"] == 501 and env.bridge.pruned == [5]


def test_later_changes_wait_for_quiet_and_for_the_minimum_interval(env):
    env.add("a"); env.clk.advance(40); assert env.b.tick()
    env.add("b")
    env.clk.advance(30); assert env.b.tick() is False                          # changed 30 s ago: not quiet yet
    env.add("c"); env.clk.advance(100); assert env.b.tick() is False           # quiet again only 100 s, and 170 s since last backup
    env.clk.advance(30); assert env.b.tick() is False                          # quiet 130 s, but < 600 s since the last backup
    env.clk.advance(500); assert env.b.tick() is True and len(env.bridge.uploads) == 2
    assert Meta(decrypt_latest(env)).lookup("/c") is not None
    env.clk.advance(5000); assert env.b.tick() is False                        # nothing changed since: no pointless backups


def test_clean_shutdown_backs_up_pending_changes_only(env):
    env.add("a"); env.clk.advance(40); env.b.tick()
    assert env.b.final() is False and len(env.bridge.uploads) == 1             # nothing changed
    env.add("b"); assert env.b.final() is True and len(env.bridge.uploads) == 2     # changed 0 s ago: shutdown does not wait for quiet


def test_failed_upload_is_retried_after_a_minute_and_never_crashes(env):
    env.add("a"); env.clk.advance(40); env.bridge.fail = 2
    assert env.b.tick() is False and env.b.error == "ConnectionError"
    env.clk.advance(RETRY_AFTER - 5); assert env.b.tick() is False and env.bridge.fail == 1     # still backing off: no new attempt
    env.clk.advance(10); assert env.b.tick() is False and env.bridge.fail == 0                    # second injected failure
    env.clk.advance(RETRY_AFTER + 1); assert env.b.tick() is True and env.b.error == ""


def test_prune_failure_does_not_fail_the_backup(env):
    env.add("a"); env.clk.advance(40); env.bridge.prune_fail = True
    assert env.b.tick() is True and env.b.error == ""


def test_changes_made_by_another_process_are_noticed(env, tmp_path):
    env.add("a"); env.clk.advance(40); env.b.tick()
    other = Meta(tmp_path / "d.db"); other.create(ROOT_ID, "from-cli", False, size=1)           # e.g. `cli trash restore`
    env.clk.advance(1000); assert env.b.tick() is False                                          # first tick notices the change...
    env.clk.advance(130); assert env.b.tick() is True and Meta(decrypt_latest(env)).lookup("/from-cli")


def test_a_restart_after_a_backup_does_not_back_up_again(env, tmp_path):
    env.add("a"); env.clk.advance(40); env.b.tick()
    again = Backuper(env.meta, env.bridge, env.master, clock=env.clk, state_path=env.tmp / 'last_backup.json')
    assert again.last_backup()["msg_id"] == 501 and again.dirty() is False
    env.clk.advance(100000); assert again.tick() is False and len(env.bridge.uploads) == 1


def test_only_one_backup_runs_at_a_time(env):
    env.add("a"); env.clk.advance(40)
    assert env.b._mu.acquire(blocking=False)
    try: assert env.b.backup_now() is False
    finally: env.b._mu.release()


def test_it_is_a_working_thread_and_the_backup_state_does_not_dirty_the_database(env):
    """regression: an attribute named _started broke Thread.start(); writing state into the DB made it look changed forever."""
    env.b.poll = 0.01; env.b.first_after = 0; env.add("x"); env.b.start()
    import time as _t
    for _ in range(300):
        if env.bridge.uploads: break
        _t.sleep(0.01)
    env.b.stop(); env.b.join(2)
    assert len(env.bridge.uploads) == 1 and env.b.dirty() is False and env.b.final() is False


def test_changes_made_before_a_restart_are_still_backed_up(env):
    """found by 'verify backup': a restart treated every change since the last backup as already backed up."""
    env.add("one"); env.b.backup_now()
    env.add("two")                                                    # changed after the backup...
    b2 = Backuper(env.meta, env.bridge, env.master, clock=env.clk, state_path=env.tmp / "last_backup.json")   # ...then a restart
    assert b2.dirty() is True
    b2.backup_now()
    b3 = Backuper(env.meta, env.bridge, env.master, clock=env.clk, state_path=env.tmp / "last_backup.json")   # nothing new: clean
    assert b3.dirty() is False

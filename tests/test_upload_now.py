"""Native-drive copies arrive whole, so they upload at once; FUSE writes (pieces) still wait to go quiet."""
import os

from tgdrive.uploader import Uploader, WriteTracker
from tests.test_fs_write import env, node, put  # noqa: F401  (fixture)


def test_tracker_complete_flag():
    t = WriteTracker(); woke = []
    t.on_complete = lambda: woke.append(1)
    t.touch(1)
    assert not t.is_quiet(1, 5)                                     # a piece just arrived: wait
    t.touch(1, complete=True)
    assert t.is_quiet(1, 5) and woke == [1]                         # whole file: go now, and the uploader is woken
    t.open_writer(1)
    assert not t.is_quiet(1, 5)                                     # someone opened it for writing again
    t.close_writer(1)
    assert not t.is_quiet(1, 5)                                     # ...so the normal quiet wait applies again


def test_whole_file_uploads_without_the_quiet_wait(env):  # noqa: F811
    up = Uploader(env.meta, env.tg, b"k" * 32, env.tracker, env.tmp / "staging", quiet=5.0)
    put(env.fs, "/fuse.txt", b"f" * 3000)                           # FUSE path: written in pieces
    assert up.run_once() is False                                   # waits for 5 quiet seconds
    nid = node(env, "/fuse.txt")["id"]
    env.tracker.touch(nid, complete=True)                           # what fpserver.put_commit does
    assert up.run_once() is True and node(env, "/fuse.txt")["state"] == "uploaded"


def test_a_file_whose_copy_is_not_attached_yet_is_skipped_not_failed(env):  # noqa: F811
    nid = env.meta.create(1, "new.txt", False, size=10, state="staged")["id"]   # the moment between create and attach
    assert env.up.run_once() is False and not env.up.stuck
    f = env.tmp / "staging" / f"{nid}.stage"; f.write_bytes(b"0123456789")
    env.meta.update(nid, staging=str(f))
    env.tracker.touch(nid, complete=True)
    assert env.up.run_once() is True and env.meta.get(nid)["state"] == "uploaded"

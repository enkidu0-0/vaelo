"""Upload problems: internet trouble never turns into a problem, real problems get plain words, Finder gets a badge,
the menu bar lists them and alerts once, and "try again now" / copying the file in again retries."""
import errno
import os

from tgdrive import menubar
from tgdrive.fpserver import FpServer
from tgdrive.upload_errors import MISSING, explain, is_transient
from tgdrive.uploader import MAX_TRIES, NET_RETRY_MAX, RETRY_AFTER, Uploader
from tests.test_fs_write import env, node, put  # noqa: F401  (fixture)


class TelegramSaid(Exception):                    # shaped like a Telethon RPCError
    def __init__(self, message): super().__init__(message); self.message = message


class FloodWaitError(Exception):
    pass


def test_what_counts_as_internet_trouble():
    for e in (ConnectionError("x"), TimeoutError("x"), OSError(errno.ENETUNREACH, "x"), FloodWaitError("wait 30")):
        assert is_transient(e), e
    for e in (FileNotFoundError("x"), PermissionError("x"), OSError(errno.ENOSPC, "x"), TelegramSaid("FILE_PARTS_INVALID"),
              RuntimeError("x")):
        assert not is_transient(e), e


def test_plain_words():
    assert explain(FileNotFoundError("x")) == MISSING
    assert "disk is full" in explain(OSError(errno.ENOSPC, "x"))
    assert explain(TelegramSaid("FILE_PARTS_INVALID")) == "telegram refused it (file_parts_invalid)."
    assert "RuntimeError" in explain(RuntimeError("boom"))


def fail_until_stuck(env, nid):  # noqa: F811
    for _ in range(MAX_TRIES + 1):
        if nid in env.up._fail:
            env.up._fail[nid] = (env.up._fail[nid][0], 0)          # skip the wait
        env.up.run_once()


def test_no_internet_never_becomes_a_problem_and_backs_off(env):  # noqa: F811
    put(env.fs, "/a.bin", b"x" * 5000)
    nid = node(env, "/a.bin")["id"]
    env.tg.fail_uploads = 99                                        # ConnectionError every time
    waits = []
    for _ in range(12):
        if nid in env.up._fail:
            env.up._fail[nid] = (env.up._fail[nid][0], 0)
        env.up.run_once()
        tries, nxt = env.up._fail[nid]
        waits.append(round(nxt - __import__("time").time()))
    assert not env.up.stuck and env.up.problems() == []
    assert waits[0] == RETRY_AFTER and waits[1] == 2 * RETRY_AFTER and waits[-1] == NET_RETRY_MAX
    env.tg.fail_uploads = 0
    env.up._fail[nid] = (env.up._fail[nid][0], 0)
    assert env.up.run_once() and node(env, "/a.bin")["state"] == "uploaded"


def test_real_problem_badge_list_and_try_again(env):  # noqa: F811
    touched = []
    env.up.on_problem = touched.append
    put(env.fs, "/b.bin", b"y" * 5000)
    nid = node(env, "/b.bin")["id"]
    env.tg.fail_uploads = 99
    env.tg.fail_with = lambda: TelegramSaid("FILE_PARTS_INVALID")
    fail_until_stuck(env, nid)
    assert env.up.problems() == [dict(id=nid, name="b.bin", error="telegram refused it (file_parts_invalid).")]
    assert touched == [nid]                                         # Finder is told once
    # Finder: red badge reason in the item
    srv = FpServer(env.meta, env.cache, b"k" * 32, "/tmp/unused.sock", fs=env.fs, problems=lambda: env.up.stuck)
    assert srv.item(node(env, "/b.bin"))["upload_error"].startswith("telegram refused")
    # "try again now" (the menu bar creates the request file; the loop calls retry_all)
    env.tg.fail_uploads = 0
    env.up.retry_all()
    assert env.up.problems() == [] and touched == [nid, nid]
    assert env.up.run_once() and node(env, "/b.bin")["state"] == "uploaded"
    assert "upload_error" not in srv.item(node(env, "/b.bin"))


def test_copying_the_file_in_again_retries_at_once(env):  # noqa: F811
    put(env.fs, "/c.bin", b"z" * 5000)
    nid = node(env, "/c.bin")["id"]
    env.tg.fail_uploads = 99
    env.tg.fail_with = lambda: RuntimeError("nope")
    fail_until_stuck(env, nid)
    assert nid in env.up.stuck
    env.tg.fail_uploads = 0
    fh = env.fs.open("/c.bin", os.O_WRONLY)                         # overwrite = new generation
    env.fs.write("/c.bin", b"new content", 0, fh); env.fs.release("/c.bin", fh)
    assert env.up.run_once() and node(env, "/c.bin")["state"] == "uploaded" and not env.up.stuck


def test_missing_copy_and_deleted_files(env):  # noqa: F811
    put(env.fs, "/d.bin", b"d" * 5000)
    n = node(env, "/d.bin")
    os.unlink(n["staging"])
    env.up.run_once()
    assert env.up.problems() == [dict(id=n["id"], name="d.bin", error=MISSING)]
    env.fs.unlink("/d.bin")                                         # deleted: no longer a problem
    assert env.up.problems() == []


def test_retry_request_file_is_picked_up(env, tmp_path):  # noqa: F811
    up = Uploader(env.meta, env.tg, b"k" * 32, env.tracker, env.tmp / "staging", quiet=0.0, poll=0.05,
                  retry_path=tmp_path / "retry")
    up.stuck[5] = "x"; up._stuck_gen[5] = 1
    (tmp_path / "retry").write_text("retry")
    up.start()
    try:
        for _ in range(100):
            if not up.stuck and not (tmp_path / "retry").exists():
                break
            __import__("time").sleep(0.02)
        assert not up.stuck and not (tmp_path / "retry").exists()
    finally:
        up.stop()


def test_touch_change_puts_the_node_in_the_feed(env):  # noqa: F811
    put(env.fs, "/e.bin", b"e" * 10)
    nid = node(env, "/e.bin")["id"]
    before = env.meta.change_seq()
    env.meta.touch_change(nid)
    assert env.meta.change_seq() == before + 1
    assert [c["node_id"] for c in env.meta.changes_since(before)] == [nid]


def test_menu_rows_and_alerts():
    st = {"problems": [dict(id=i, name=f"f{i}.jpg", error="why") for i in range(7)]}
    rows = menubar.problem_rows(st)
    assert rows[0] == "f0.jpg · why" and len(rows) == 6 and rows[-1] == "and 2 files more"
    one = {"problems": [dict(id=1, name="photo.jpg", error=MISSING)]}
    alert, seen = menubar.new_alert(one, set())
    assert alert == ("photo.jpg couldn't upload", MISSING)
    assert menubar.new_alert(one, seen)[0] is None                  # alerted once only
    alert, seen = menubar.new_alert(st, seen)
    assert alert[0] == "7 files couldn't upload"
    _, seen = menubar.new_alert({"problems": []}, seen)             # gone -> forgotten
    assert menubar.new_alert(one, seen)[0] is not None              # came back -> alerts again

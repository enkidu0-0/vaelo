import time

from tgdrive import menubar, paths
from tgdrive.menubar import summarize
from tgdrive.uploader import Uploader

NOW = 1000.0


def st(**kw):
    base = dict(state="mounted", updated=NOW - 1, queued=0, uploads=[], problems=[])
    base.update(kw)
    return base


def test_not_set_up():
    v = summarize(None, set_up=False, now=NOW)
    assert (v.dot, v.action) == ("gray", "setup")


def test_connected_idle():
    v = summarize(st(), True, now=NOW)
    assert (v.dot, v.title, v.action, v.progress) == ("green", "connected", "pause", None)


def test_uploading_shows_count_and_percent():
    v = summarize(st(queued=2, uploads=[dict(name="a", percent=40), dict(name="b", percent=44)]), True, now=NOW)
    assert v.detail == "uploading 2 files · 42%" and abs(v.progress - 0.42) < 1e-9 and v.dot == "green"


def test_one_file_is_singular_and_waiting():
    assert summarize(st(queued=1), True, now=NOW).detail == "1 file waiting to upload"


def test_paused_by_flag_or_status():
    assert summarize(st(queued=3), True, paused_flag=True, now=NOW).title == "uploads paused"
    v = summarize(st(queued=3, paused=True), True, now=NOW)
    assert (v.dot, v.action, v.detail) == ("amber", "resume", "3 files waiting")


def test_logged_out_wins_even_when_status_is_old():
    v = summarize(st(state="logged_out", updated=NOW - 999), True, now=NOW)
    assert (v.dot, v.action, v.badge) == ("red", "login", True)


def test_stale_status_means_drive_is_off():
    v = summarize(st(updated=NOW - 60), True, now=NOW)
    assert (v.title, v.action) == ("drive is off", "start")
    assert summarize(None, True, now=NOW).title == "drive is off"
    assert summarize(st(state="stopped"), True, now=NOW).title == "drive is off"


def test_error_and_starting_and_problem_files():
    assert summarize(st(state="error", message="mount failed"), True, now=NOW).detail == "mount failed"
    assert summarize(st(state="mounting"), True, now=NOW).title == "starting…"
    v = summarize(st(problems=[dict(id=1, error="x")]), True, now=NOW)
    assert (v.dot, v.detail, v.badge) == ("amber", "1 file couldn't upload", True)


def test_read_status_tolerates_missing_and_broken(tmp_path):
    assert menubar.read_status(tmp_path / "nope.json") is None
    (tmp_path / "s.json").write_text("{not json")
    assert menubar.read_status(tmp_path / "s.json") is None


def test_uploader_pause_flag(tmp_path):
    flag = tmp_path / "paused"
    up = Uploader(None, None, b"k" * 32, None, tmp_path, pause_path=flag)
    assert not up.paused()
    flag.write_text("x")
    assert up.paused() and up.run_once() is False              # returns before touching meta (None would crash otherwise)
    flag.unlink()
    assert not up.paused()


def test_menu_builds_without_pyobjc_errors(tmp_path):
    """Builds the real native menu in a throw-away process (a bad selector signature fails here, not on the author's Mac)."""
    import os
    import subprocess
    import sys
    env = dict(os.environ, TGDRIVE_DEV="1")
    code = ("from tgdrive import paths; import pathlib; paths.MENUBAR_LOCK = pathlib.Path(%r); "
            "from tgdrive import menubar; raise SystemExit(menubar.run(selftest=True))" % str(tmp_path / "lock"))
    r = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr[-800:]


def test_open_drive_is_started_by_launchd(tmp_path, monkeypatch):
    from tgdrive import shortcut
    seen = []
    monkeypatch.setattr(paths, "MOUNT_POINT", tmp_path / "Vaelo Test")
    monkeypatch.setattr(shortcut.subprocess, "Popen", lambda args, **kw: seen.append(args))
    shortcut.open_drive()
    args = seen[0]
    assert args[:2] == ["/bin/launchctl", "submit"] and args[args.index("--") + 1:args.index("--") + 3] == ["/bin/sh", "-c"]
    label = args[args.index("-l") + 1]
    assert f"/usr/bin/open '{tmp_path}/Vaelo Test'" in args[-1] and f"launchctl remove {label}" in args[-1]

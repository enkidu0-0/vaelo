"""The Windows parts that can be checked on any computer (pure logic). The real thing is exercised by CI on a Windows runner."""
import os
import subprocess
import sys

import pytest

from tgdrive import drive_component, fsutil, service_win, tray_win


def test_tray_restarts_a_dead_drive_but_not_one_that_was_stopped_on_purpose():
    st = lambda s: {"state": s}
    assert tray_win.should_restart(st("mounted"), running=False, first_check=False)          # died while it was mounted
    assert tray_win.should_restart(st("error"), running=False, first_check=False)            # crashed with an error: try again
    assert not tray_win.should_restart(st("mounted"), running=True, first_check=True)        # alive: nothing to do
    assert not tray_win.should_restart(st("stopped"), running=False, first_check=False)      # a clean stop is not undone
    assert tray_win.should_restart(st("stopped"), running=False, first_check=True)           # ...but the next login starts it again
    assert not tray_win.should_restart(st("logged_out"), running=False, first_check=True)    # never when logged out
    assert not tray_win.should_restart(st("not_set_up"), running=False, first_check=True)
    assert tray_win.should_restart(None, running=False, first_check=True)                    # first start ever after set-up: no status yet


def test_tray_icon_is_drawn_for_every_state():
    for dot in tray_win.COLORS:
        img = tray_win.make_icon(dot, badge=True)
        assert img.size == (64, 64) and img.mode == "RGBA"


def test_login_entry_quotes_a_path_with_spaces(monkeypatch):
    from tgdrive import service
    monkeypatch.setattr(service, "program_args", lambda mode="daemon", *more: [r"C:\Program Files\Vaelo\Vaelo.exe", mode, *more])
    assert service_win.run_command() == '"C:\\Program Files\\Vaelo\\Vaelo.exe" app'


def test_write_at_without_pwrite_matches_pwrite(tmp_path, monkeypatch):
    a, b = tmp_path / "a", tmp_path / "b"
    for p in (a, b):
        p.write_bytes(b"0123456789")
    fsutil.write_at(str(a), b"XY", 4)
    fsutil.write_at(str(a), b"Z", 14)                       # past the end: zero filled
    if hasattr(os, "pwrite"):
        monkeypatch.delattr(os, "pwrite")                    # what Windows looks like
    fsutil.write_at(str(b), b"XY", 4)
    fsutil.write_at(str(b), b"Z", 14)
    assert a.read_bytes() == b.read_bytes() == b"0123XY6789\x00\x00\x00\x00Z"


def test_drive_component_on_a_mac_is_fuse_t():
    if sys.platform == "win32":
        pytest.skip("mac only")
    from tgdrive import fuse_installer
    assert drive_component.is_installed() == fuse_installer.is_installed()
    assert type(drive_component.new_installer()).__name__ == "FuseInstaller"


def test_winfsp_installer_says_so_when_its_msi_is_missing(monkeypatch):
    monkeypatch.setattr(drive_component, "bundled_msi", lambda: None)
    inst = drive_component.WinfspInstaller()
    inst.start()
    inst._thread.join(5)
    st = inst.progress()
    assert st["phase"] == "error" and "reinstall" in st["message"]


def test_junk_names_include_windows_thumbnails():
    from tgdrive.fs import is_junk
    assert is_junk("Thumbs.db") and is_junk("desktop.ini") and is_junk(".DS_Store") and not is_junk("report.pdf")


def test_setup_page_address_has_no_query_on_windows(monkeypatch):
    from tgdrive import paths, setup_app
    monkeypatch.setattr(paths, "IS_WIN", True)
    assert "?" not in setup_app.page_url() and setup_app.page_url().endswith("index.html#app=1")
    monkeypatch.setattr(paths, "IS_WIN", False)
    assert setup_app.page_url().startswith("file://") and setup_app.page_url().endswith("index.html?app=1")


def test_a_chunk_being_written_by_another_thread_is_waited_for(tmp_path, monkeypatch):
    """What Windows does while a file is being put in place: opening it says 'permission denied' for a moment."""
    from pathlib import Path
    from tgdrive.cache import ChunkCache
    cache = ChunkCache(tmp_path / "c", None, 10**9, prefetch=0)
    cache.put(1, 0, b"chunk")
    real, denied = Path.read_bytes, [3]

    def busy(self):
        if denied[0]:
            denied[0] -= 1
            raise PermissionError("busy")
        return real(self)
    monkeypatch.setattr(Path, "read_bytes", busy)
    assert cache.get(1, 0) == b"chunk" and denied[0] == 0
    real_replace = os.replace

    def held_open(src, dst):
        raise PermissionError("held open")
    monkeypatch.setattr(os, "replace", held_open)
    cache.put(1, 0, b"chunk")                                # already there: no error, no leftover file
    monkeypatch.setattr(os, "replace", real_replace)
    assert [f.name for f in (tmp_path / "c" / "1").iterdir()] == ["0"]

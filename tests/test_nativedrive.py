"""The app's view of the native Finder drive: the helper's JSON -> what the UI needs (the helper itself is Swift, tested live)."""
from tgdrive import nativedrive
from tgdrive.nativedrive import parse_status


def test_status_registered_and_enabled():
    r = {"ok": True, "domains": [{"id": "vaelo", "name": "Vaelo", "enabled": True, "path": "/Users/x/Library/CloudStorage/Vaelo-Vaelo"}]}
    assert parse_status(r, "vaelo") == {"available": True, "registered": True, "enabled": True,
                                        "path": "/Users/x/Library/CloudStorage/Vaelo-Vaelo"}


def test_status_registered_but_switched_off_or_missing():
    off = {"ok": True, "domains": [{"id": "vaelo", "name": "Vaelo", "enabled": False, "path": ""}]}
    assert parse_status(off, "vaelo")["enabled"] is False and parse_status(off, "vaelo")["registered"] is True
    other = {"ok": True, "domains": [{"id": "something-else", "name": "X", "enabled": True, "path": "/p"}]}
    assert parse_status(other, "vaelo") == {"available": True, "registered": False, "enabled": False, "path": ""}
    assert parse_status({"ok": True, "domains": []}, "vaelo")["registered"] is False


def test_status_when_the_app_has_no_extension_or_the_helper_fails():
    assert parse_status({"ok": False, "error": "not built into this app"}, "vaelo")["available"] is False
    assert parse_status({"ok": False, "error": "timeout"}, "vaelo") == {"available": True, "registered": False, "enabled": False, "path": ""}


def test_running_from_source_never_touches_macos(monkeypatch):
    assert nativedrive.host_binary() is None                      # not frozen: no helper
    assert nativedrive.ensure_registered()["ok"] is False
    assert nativedrive.drive_path() is None


def test_drive_path_only_when_switched_on(monkeypatch):
    monkeypatch.setattr(nativedrive, "status", lambda: {"available": True, "registered": True, "enabled": False, "path": "/p"})
    assert nativedrive.drive_path() is None
    monkeypatch.setattr(nativedrive, "status", lambda: {"available": True, "registered": True, "enabled": True, "path": "/p"})
    assert str(nativedrive.drive_path()) == "/p"

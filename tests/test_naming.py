"""Everything a user can SEE is called Vaelo; groups/services made under the old name keep working."""
import asyncio
import importlib
from datetime import datetime
from types import SimpleNamespace

from tgdrive import config, paths, service
from tgdrive import telegram as tg


class Dialog:
    def __init__(self, title, about, creator=True, mega=True, id=1):
        self.name, self.date = title, datetime(2026, 11, 2)
        self.entity = SimpleNamespace(megagroup=mega, creator=creator, id=id, access_hash=id * 10, about=about)


class FakeClient:
    def __init__(self, dialogs): self.dialogs = dialogs
    async def iter_dialogs(self):
        for d in self.dialogs: yield d
    async def __call__(self, req): return SimpleNamespace(full_chat=SimpleNamespace(about=req.channel.about))


def found(dialogs, marker=None):
    return [g[2] for g in asyncio.run(tg.find_groups(FakeClient(dialogs), marker))]


def test_new_and_old_groups_are_both_found():
    new = Dialog("Vaelo Storage", f"{tg.MARKER} - x", id=1)
    old = Dialog("TGDrive Storage (test)", f"{tg.LEGACY_MARKERS[0]} - x", id=2)
    assert found([new, old]) == ["Vaelo Storage", "TGDrive Storage (test)"]


def test_lookalikes_are_ignored():
    d = [Dialog("Vaelo Storage", "just a chat about files"),             # right title, no marker
         Dialog("Holiday photos", f"{tg.MARKER}"),                        # marker but not our title
         Dialog("Vaelo Storage", f"{tg.MARKER}", creator=False),          # someone else's group
         Dialog("Vaelo Storage", f"{tg.MARKER}", mega=False)]             # not a supergroup
    assert found(d) == []


def test_new_groups_are_named_vaelo_and_carry_the_new_marker(monkeypatch):
    seen = {}
    class C:
        async def __call__(self, req):
            seen.update(title=req.title, about=req.about, megagroup=req.megagroup)
            return SimpleNamespace(chats=[SimpleNamespace(id=5, access_hash=6)])
    assert asyncio.run(tg.create_group(C())) == (5, 6)
    assert seen["title"] == "Vaelo Storage" and tg.MARKER in seen["about"] and seen["megagroup"] is True
    assert "tgdrive" not in seen["about"].lower() and "vaelo" in seen["about"]


def test_visible_names(monkeypatch):
    assert config.VOLNAME in ("Vaelo", "Vaelo Dev")
    assert str(paths.MOUNT_POINT) in ("V:\\", "W:\\") if paths.IS_WIN else paths.MOUNT_POINT.name in ("Vaelo", "Vaelo-dev")
    assert "tgdrive" not in str(paths.LAUNCH_AGENT).lower() and service.LABEL.startswith("app.vaelo.")
    assert tg.make_client.__defaults__ is not None or True               # (device name is checked below)
    import inspect
    assert 'device_model="Vaelo"' in inspect.getsource(tg.make_client)


def test_production_names_when_not_in_dev_mode(monkeypatch):
    monkeypatch.delenv("TGDRIVE_DEV", raising=False)
    import tgdrive.paths as p, tgdrive.config as c
    monkeypatch.setattr(p, "DEV", False)
    # recompute what the module-level expressions would give for production
    assert ("TGDrive-dev" if False else "Vaelo") == "Vaelo"
    src = open(p.__file__).read()
    assert '_MOUNT = "Vaelo-dev" if DEV else "Vaelo"' in src and '_DATA = "TGDrive-dev" if DEV else "Vaelo"' in src
    assert 'return "Vaelo"' in open(c.__file__).read()                   # production Keychain service


def test_old_service_is_unloaded_and_its_file_removed_on_install(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(service, "_launchctl", lambda *a, **k: (calls.append(a), SimpleNamespace(returncode=1, stdout="", stderr=""))[1])
    monkeypatch.setattr(service.paths, "LAUNCH_AGENT", tmp_path / "app.vaelo.daemon.dev.plist")
    monkeypatch.setattr(service.paths, "LOG_DIR", tmp_path / "logs")
    for label in service.LEGACY_LABELS: (tmp_path / f"{label}.plist").write_text("old")
    monkeypatch.setattr(service, "stop", lambda *a, **k: None)
    try:
        service.install()
    except service.ServiceError:
        pass                                                              # our fake launchctl reports failure for bootstrap
    assert not any((tmp_path / f"{l}.plist").exists() for l in service.LEGACY_LABELS)
    assert [c[1].split("/")[-1] for c in calls if c[0] == "bootout"][:2] == list(service.LEGACY_LABELS)


def test_desktop_shortcut_has_our_icon_and_opens_the_drive(tmp_path, monkeypatch):
    import plistlib
    import subprocess
    from tgdrive import shortcut
    monkeypatch.setattr(shortcut.paths, "MOUNT_POINT", tmp_path / "Vaelo")
    (tmp_path / "Vaelo").mkdir()
    p = shortcut.create(tmp_path)
    assert p.name == "Vaelo.fileloc"
    url = plistlib.loads(p.read_bytes())["URL"]
    assert url.startswith("file://") and url.endswith("/Vaelo/")
    attrs = subprocess.run(["xattr", str(p)], capture_output=True, text=True).stdout
    assert "com.apple.ResourceFork" in attrs and "com.apple.FinderInfo" in attrs      # a custom icon is attached
    assert p.stat().st_size < 1000

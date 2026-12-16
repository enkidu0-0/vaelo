import asyncio
import plistlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from tgdrive import backup, crypto, service, settings


def test_plist_is_restart_on_crash_but_not_on_clean_exit():
    d = service.plist_dict()
    assert d["Label"].startswith("app.vaelo.daemon") and d["RunAtLoad"] is True
    assert d["KeepAlive"] == {"SuccessfulExit": False} and d["ThrottleInterval"] == 10
    assert d["ProgramArguments"][-1] == "daemon" and "~" not in "".join(d["ProgramArguments"])
    plistlib.dumps(d)                                                  # serialisable


def test_dev_plist_sets_dev_env_and_working_directory(monkeypatch):
    monkeypatch.setattr(service.paths, "DEV", True)
    assert service.plist_dict()["EnvironmentVariables"]["TGDRIVE_DEV"] == "1"
    assert service.plist_dict()["WorkingDirectory"] == str(Path(service.__file__).resolve().parent.parent)   # whatever the clone is called


def test_frozen_app_uses_its_own_binary(monkeypatch):
    monkeypatch.setattr(service, "FROZEN", True)
    args = service.program_args()
    assert args[-1] == "daemon" and "-m" not in args and "WorkingDirectory" not in service.plist_dict()


def test_translocated_app_is_refused(monkeypatch):
    monkeypatch.setattr(service.sys, "executable", "/private/var/folders/x/AppTranslocation/ABC/d/Vaelo.app/Contents/MacOS/Vaelo")
    with pytest.raises(service.ServiceError, match="applications folder"):
        service.install()


def test_settings_roundtrip_and_limits(tmp_path, monkeypatch):
    monkeypatch.setattr(settings.paths, "APP_SUPPORT", tmp_path)
    assert settings.load()["cache_limit_gb"] == 5
    settings.save(cache_limit_gb=12)
    assert settings.load()["cache_limit_gb"] == 12 and settings.cache_limit_bytes() == 12 * 1024**3
    settings.save(cache_limit_gb=9999); assert settings.cache_limit_bytes() == 200 * 1024**3     # clamped
    (tmp_path / "settings.json").write_text("garbage"); assert settings.load()["cache_limit_gb"] == 5


class FakeMsg:
    def __init__(self, id, message, blob): self.id, self.message, self.file, self.blob = id, message, True, blob


class FakeClient:
    def __init__(self): self.msgs, self.deleted = [], []
    async def send_file(self, peer, path, caption="", **kw):
        m = FakeMsg(len(self.msgs) + 1, caption, open(path, "rb").read()); self.msgs.insert(0, m); return m
    async def iter_messages(self, peer, search=None, limit=None):
        for m in self.msgs: yield m
    async def download_media(self, msg, file=None): open(file, "wb").write(msg.blob)
    async def delete_messages(self, peer, ids): self.deleted += ids; self.msgs = [m for m in self.msgs if m.id not in ids]


def test_backup_roundtrip_wrong_key_and_pruning(tmp_path):
    master, c = crypto.new_key(), FakeClient()
    db = tmp_path / "drive.db"; db.write_bytes(b"SQLite file with secret names " * 500)
    mid = asyncio.run(backup.upload(c, None, master, db))
    msg = asyncio.run(backup.find_latest(c, None)); assert msg.id == mid and msg.message.startswith("#tgdrive-db v1 ")
    assert b"secret names" not in msg.blob                                    # what Telegram holds is ciphertext
    out = tmp_path / "restored.db"; asyncio.run(backup.download_and_decrypt(c, None, master, msg, out))
    assert out.read_bytes() == db.read_bytes()
    with pytest.raises(crypto.InvalidTag):
        asyncio.run(backup.download_and_decrypt(c, None, crypto.new_key(), msg, tmp_path / "x.db"))
    for _ in range(6): asyncio.run(backup.upload(c, None, master, db))
    assert asyncio.run(backup.prune(c, None, keep=5)) == 2 and len(c.msgs) == 5
    assert asyncio.run(backup.find_latest(FakeClient(), None)) is None


def test_ignores_other_messages_in_the_group(tmp_path):
    c = FakeClient(); c.msgs.append(FakeMsg(1, "hello there", b"x")); assert asyncio.run(backup.find_latest(c, None)) is None

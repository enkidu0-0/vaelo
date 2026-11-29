"""'Verify my backup': a dry-run restore against a fake Telegram (real crypto, real database, real cache)."""
import asyncio
import datetime
import json
from pathlib import Path

import pytest

from tgdrive import backup, crypto, verifier as vmod
from tgdrive.backuper import Backuper
from tgdrive.cache import ChunkCache
from tgdrive.fs import TgDrive
from tgdrive.meta import Meta
from tgdrive.uploader import Uploader, WriteTracker
from tgdrive.verifier import Verifier
from tests.fake import FakeTelegram
from tests.test_fs_write import put


class Msg:
    def __init__(self, caption, blob): self.message, self.blob = caption, blob; self.date = datetime.datetime.now(datetime.timezone.utc)


class Bridge:
    """The bits of the real bridge the backuper + verifier use: named uploads (backups) and run(coroutine)."""
    client = group = None
    def __init__(self, tg): self.tg, self.backups = tg, []
    def upload_named(self, path, name, caption, size): self.backups.append(Msg(caption, Path(path).read_bytes())); return 900 + len(self.backups)
    def prune_backups(self, keep): pass
    def run(self, coro, timeout=60): return asyncio.run(coro)


@pytest.fixture
def env(tmp_path, monkeypatch):
    master, tg, tracker = crypto.new_key(), FakeTelegram(), WriteTracker()
    meta = Meta(tmp_path / "d.db")
    (tmp_path / "staging").mkdir()
    cache = ChunkCache(tmp_path / "cache", tg, 10**9, prefetch=0, parts_lookup=meta.parts_of)
    fs = TgDrive(meta, cache, master, tmp_path / "staging", tmp_path / "staging", tracker)
    up = Uploader(meta, tg, master, tracker, tmp_path / "staging", quiet=0.0)
    bridge = Bridge(tg)
    b = Backuper(meta, bridge, master, state_path=tmp_path / "last.json")

    async def find_latest(client, peer):
        return bridge.backups[-1] if bridge.backups else None

    async def download_and_decrypt(client, peer, key, msg, dest):
        enc = tmp_path / "dl.enc"; enc.write_bytes(msg.blob)
        crypto.decrypt_file(enc, str(dest), key, bytes.fromhex(msg.message.split()[2]))
    monkeypatch.setattr(vmod.backup, "find_latest", find_latest)
    monkeypatch.setattr(vmod.backup, "download_and_decrypt", download_and_decrypt)

    class E: pass
    e = E(); e.fs, e.meta, e.tg, e.up, e.bridge, e.b, e.cache, e.master, e.tmp = fs, meta, tg, up, bridge, b, cache, master, tmp_path
    e.v = lambda key=None: Verifier(meta, bridge, cache, key or master, b, tmp_path / "req.json", tmp_path / "res.json")
    return e


def fill(e, n=4):
    for i in range(n):
        put(e.fs, f"/f{i}.bin", bytes([i]) * (70_000 + i))
    while e.up.run_once():
        pass


def test_a_healthy_drive_verifies_and_a_stale_backup_is_refreshed_first(env):
    fill(env)
    assert env.bridge.backups == []                                   # never backed up yet ...
    r = env.v().verify("x")
    assert r["ok"], r
    assert len(env.bridge.backups) == 1                               # ... so verify made a fresh one first
    assert r["files_in_backup"] == r["files_here"] == 4 and r["sampled"] == r["sample_ok"] == 4


def test_wrong_key_is_reported(env):
    fill(env, 2); env.b.backup_now()
    r = env.v(key=crypto.new_key()).verify()
    assert not r["ok"] and "does not open with your key" in r["error"]


def test_no_backup_and_missing_file_data_are_reported(env, monkeypatch):
    r = env.v().verify()
    assert not r["ok"] and "no backup found" in r["error"]
    fill(env, 3)
    env.b.backup_now()
    for n in env.meta._all("SELECT msg_id FROM nodes WHERE msg_id IS NOT NULL"):
        env.tg.delete([n["msg_id"]])                                  # the file bytes vanished from telegram
    env.cache.close(); env.v().cache = None
    cache2 = ChunkCache(env.tmp / "cache2", env.tg, 10**9, prefetch=0, parts_lookup=env.meta.parts_of)
    v = env.v(); v.cache = cache2
    r = v.verify()
    assert not r["ok"] and ("could not be read back" in r["error"] or "verification failed" in r["error"])


def test_request_file_round_trip(env):
    fill(env, 1)
    v = env.v()
    Path(v.request_path).write_text(json.dumps({"id": "abc"}))
    assert v.tick() is True and not Path(v.request_path).exists()
    res = json.loads(Path(v.result_path).read_text())
    assert res["id"] == "abc" and res["done"] and res["ok"]
    assert v.tick() is False                                          # nothing pending


def test_a_backup_that_is_behind_is_refreshed_and_verified(env):
    fill(env, 2); env.b.backup_now()
    put(env.fs, "/late.bin", b"z" * 5000)
    while env.up.run_once():
        pass
    env.b._backed_up_token = env.meta.change_token()                  # simulate the old restart bug: backuper thinks it is clean
    r = env.v().verify()
    assert r["ok"] and r["files_in_backup"] == r["files_here"] == 3 and len(env.bridge.backups) == 2

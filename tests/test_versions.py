"""Previous versions, step 1: every overwrite saves what the replaced Telegram copy was (path, size, date, key, messages),
so it can be read back later. Fake Telegram, no mounting."""
import json
import os
import sqlite3
import time

import pytest

from tgdrive import crypto
from tgdrive.cache import ChunkCache
from tgdrive.config import CHUNK_PLAIN
from tgdrive.fs import TgDrive
from tgdrive.meta import Meta, ROOT_ID
from tgdrive.purger import Purger
from tgdrive.uploader import Uploader, WriteTracker
from tests.fake import FakeTelegram
from tests.test_fs_write import get, put


@pytest.fixture
def env(tmp_path):
    master = crypto.new_key()
    meta, tg, tracker = Meta(tmp_path / "d.db"), FakeTelegram(), WriteTracker()
    (tmp_path / "staging").mkdir(); (tmp_path / "local").mkdir()
    cache = ChunkCache(tmp_path / "cache", tg, 10**9, prefetch=0, parts_lookup=meta.parts_of)
    fs = TgDrive(meta, cache, master, tmp_path / "staging", tmp_path / "local", tracker)
    up = Uploader(meta, tg, master, tracker, tmp_path / "staging", quiet=0.0)

    class E: pass
    e = E(); e.fs, e.meta, e.tg, e.up, e.cache, e.master, e.tmp = fs, meta, tg, up, cache, master, tmp_path
    return e


def read_version(e, v) -> bytes:
    key = crypto.unwrap(e.master, v["key_wrapped"], v["file_uid"])
    return e.cache.read(v, key, 0, v["size"])


def overwrite(fs, path, data: bytes):
    fh = fs.open(path, os.O_WRONLY)
    fs.truncate(path, 0, fh); fs.write(path, data, 0, fh); fs.release(path, fh)


def test_first_upload_saves_no_version(env):
    put(env.fs, "/a.txt", b"one"); env.up.run_once()
    assert env.meta.versions_of(env.meta.lookup("/a.txt")["id"]) == []


def test_overwrite_saves_the_old_copy_and_it_reads_back(env):
    v1 = os.urandom(CHUNK_PLAIN * 2 + 77)
    put(env.fs, "/doc.bin", v1); env.up.run_once()
    n1 = env.meta.lookup("/doc.bin")
    time.sleep(0.01)
    overwrite(env.fs, "/doc.bin", b"version two"); env.up.run_once()
    (v,) = env.meta.versions_of(n1["id"])
    assert v["path"] == "/doc.bin" and v["name"] == "doc.bin" and v["size"] == len(v1) and v["mtime"] == n1["mtime"]
    assert v["msg_id"] == n1["msg_id"] and v["parts"] == [] and v["replaced_at"] > n1["mtime"]
    assert read_version(env, v) == v1 and get(env.fs, "/doc.bin") == b"version two"


def test_every_overwrite_adds_one_newest_first(env):
    put(env.fs, "/n.txt", b"v1"); env.up.run_once()
    for body in (b"v2-longer", b"v3"):
        overwrite(env.fs, "/n.txt", body); env.up.run_once()
    vs = env.meta.versions_of(env.meta.lookup("/n.txt")["id"])
    assert [read_version(env, v) for v in vs] == [b"v2-longer", b"v1"]
    assert [v["size"] for v in vs] == [9, 2]


def test_edit_in_place_saves_the_whole_old_copy(env):
    v1 = os.urandom(200_000)
    put(env.fs, "/e.bin", v1); env.up.run_once()
    fh = env.fs.open("/e.bin", os.O_RDWR); env.fs.write("/e.bin", b"EDIT", 5, fh); env.fs.release("/e.bin", fh)
    env.up.run_once()
    (v,) = env.meta.versions_of(env.meta.lookup("/e.bin")["id"])
    assert read_version(env, v) == v1


def test_emptying_a_file_saves_a_version(env):
    put(env.fs, "/t.bin", b"x" * 5000); env.up.run_once()
    env.fs.truncate("/t.bin", 0); env.up.run_once()
    (v,) = env.meta.versions_of(env.meta.lookup("/t.bin")["id"])
    assert read_version(env, v) == b"x" * 5000
    put(env.fs, "/t2.bin", b"y"); env.fs.truncate("/t2.bin", 0); env.up.run_once()   # never uploaded: nothing to save
    assert env.meta.versions_of(env.meta.lookup("/t2.bin")["id"]) == []


def test_renamed_file_keeps_its_versions_and_new_ones_get_the_new_path(env):
    put(env.fs, "/old.txt", b"a"); env.up.run_once()
    overwrite(env.fs, "/old.txt", b"b"); env.up.run_once()
    env.fs.rename("/old.txt", "/new.txt")
    overwrite(env.fs, "/new.txt", b"c"); env.up.run_once()
    vs = env.meta.versions_of(env.meta.lookup("/new.txt")["id"])
    assert [(v["path"], read_version(env, v)) for v in vs] == [("/new.txt", b"b"), ("/old.txt", b"a")]


def test_overwrite_during_upload_saves_only_what_was_in_telegram(env):
    put(env.fs, "/r.bin", b"first"); env.up.run_once()
    env.tg.during_upload = lambda: overwrite(env.fs, "/r.bin", b"third")
    overwrite(env.fs, "/r.bin", b"second"); env.up.run_once()          # thrown away: written to meanwhile
    env.tg.during_upload = None
    env.up.run_once()
    vs = env.meta.versions_of(env.meta.lookup("/r.bin")["id"])
    assert [read_version(env, v) for v in vs] == [b"first"] and get(env.fs, "/r.bin") == b"third"


def test_purging_old_messages_drops_their_versions(tmp_path):
    meta = Meta(tmp_path / "d.db")
    nid = meta.create(ROOT_ID, "f", False, size=1, state="uploaded", msg_id=10, file_uid=b"u" * 16, key_wrapped=b"k",
                      up_size=1)["id"]
    for new in (11, 12):
        meta.update(nid, state="staged")
        assert meta.commit_upload(nid, meta.get(nid)["generation"], new, b"u" * 16, b"k")[0]
    meta._db.execute("UPDATE old_versions SET replaced_at=replaced_at-? WHERE msg_id=10", (40 * 86400,))

    class B:
        deleted = []
        def delete(self, ids): self.deleted.extend(ids)

    class C:
        def drop(self, m): pass
    (tmp_path / "req.json").write_text("{}")
    Purger(meta, B(), C(), tmp_path / "req.json", tmp_path / "res.json").tick()
    assert B.deleted == [10] and [v["msg_id"] for v in meta.versions_of(nid)] == [11]


OLD_SCHEMA = """
CREATE TABLE nodes (id INTEGER PRIMARY KEY, parent_id INTEGER, name TEXT NOT NULL, is_dir INTEGER NOT NULL,
  size INTEGER NOT NULL DEFAULT 0, mtime REAL NOT NULL, ctime REAL NOT NULL, state TEXT NOT NULL DEFAULT 'uploaded',
  generation INTEGER NOT NULL DEFAULT 0, msg_id INTEGER, file_uid BLOB, key_wrapped BLOB, staging TEXT, mime TEXT,
  deleted_at REAL);
CREATE TABLE changes (node_id INTEGER PRIMARY KEY, seq INTEGER NOT NULL);
CREATE TRIGGER nodes_upd AFTER UPDATE ON nodes BEGIN
  INSERT OR REPLACE INTO changes(node_id, seq) VALUES (NEW.id, (SELECT COALESCE(MAX(seq), 0) + 1 FROM changes)); END;
INSERT INTO nodes VALUES (1, NULL, '', 1, 0, 1, 1, 'uploaded', 0, NULL, NULL, NULL, NULL, NULL, NULL);
INSERT INTO nodes VALUES (2, 1, 'up.txt', 0, 50, 1000.5, 1000, 'uploaded', 3, 77, x'00', x'00', NULL, NULL, NULL);
INSERT INTO nodes VALUES (3, 1, 'edit.txt', 0, 60, 2000.5, 2000, 'staged', 4, 78, x'00', x'00', '/s', NULL, NULL);
INSERT INTO changes VALUES (2, 5), (3, 6);
"""


def test_an_older_database_is_upgraded_without_marking_every_file_changed(tmp_path):
    db = sqlite3.connect(tmp_path / "d.db"); db.executescript(OLD_SCHEMA); db.close()
    meta = Meta(tmp_path / "d.db")
    assert (meta.get(2)["up_size"], meta.get(2)["up_mtime"]) == (50, 1000.5)
    assert meta.get(3)["up_size"] is None                              # being changed: its Telegram size isn't known here
    seqs = lambda: dict(meta._db.execute("SELECT node_id, seq FROM changes").fetchall())
    assert seqs() == {2: 5, 3: 6}                                      # the upgrade itself changed nothing for Finder
    meta.update(2, name="renamed.txt")
    assert seqs()[2] == 7                                              # the change feed still works afterwards
    meta.close(); Meta(tmp_path / "d.db").close()                      # opening again: nothing to do


# ---------- step 2: restore, open, save a copy (Versioner) ----------
from tgdrive.versioner import Versioner, copy_name, stamp


@pytest.fixture
def vw(env):
    opened = []
    w = Versioner(env.meta, env.cache, env.master, env.up.tracker, env.tmp / "staging", env.tmp / "req.json",
                  env.tmp / "res.json", env.tmp / "open", open_file=opened.append)
    w.opened = opened
    return w


def ask_w(env, w, op, node, version):
    (env.tmp / "req.json").write_text(json.dumps({"id": "r", "op": op, "node": node, "version": version}))
    assert w.tick()
    return json.loads((env.tmp / "res.json").read_text())


def two_versions(env, path="/doc.txt"):
    put(env.fs, path, b"one"); env.up.run_once()
    overwrite(env.fs, path, b"two!"); env.up.run_once()
    overwrite(env.fs, path, b"three"); env.up.run_once()
    n = env.meta.lookup(path)
    return n, env.meta.versions_of(n["id"])                  # [two!, one]


def test_restore_points_back_at_the_old_copy_and_keeps_the_current_one(env, vw):
    n, (v2, v1) = two_versions(env)
    uploads = len(env.tg.uploads)
    assert ask_w(env, vw, "restore", n["id"], v1["version_id"])["ok"]
    m = env.meta.get(n["id"])
    assert get(env.fs, "/doc.txt") == b"one" and m["msg_id"] == v1["msg_id"] and m["generation"] > n["generation"]
    assert len(env.tg.uploads) == uploads                       # nothing uploaded
    vs = env.meta.versions_of(n["id"])
    assert [read_version(env, v) for v in vs] == [b"three", b"two!"]   # "three" is now a version; v1 left the list
    assert v1["msg_id"] not in env.meta.old_versions_older_than(-1)    # in use again: a purge must never delete it
    assert n["msg_id"] in env.meta.old_versions_older_than(-1)


def test_restore_is_refused_while_the_file_is_uploading_or_gone(env, vw):
    n, (v2, v1) = two_versions(env)
    overwrite(env.fs, "/doc.txt", b"four")                       # staged, not uploaded yet
    r = ask_w(env, vw, "restore", n["id"], v1["version_id"])
    assert not r["ok"] and "uploading" in r["error"]
    env.up.run_once()
    assert not ask_w(env, vw, "restore", n["id"], 999)["ok"]
    assert not ask_w(env, vw, "restore", n["id"] + 50, v1["version_id"])["ok"]
    assert not ask_w(env, vw, "explode", n["id"], v1["version_id"])["ok"]


def test_open_makes_a_read_only_copy_and_opens_it(env, vw):
    n, (v2, v1) = two_versions(env)
    assert ask_w(env, vw, "open", n["id"], v1["version_id"])["ok"]
    (path,) = vw.opened
    assert open(path, "rb").read() == b"one" and not os.access(path, os.W_OK)
    assert os.path.basename(path) == f"doc ({stamp(v1['mtime'])}).txt"
    assert get(env.fs, "/doc.txt") == b"three"                  # nothing in the drive changed
    assert ask_w(env, vw, "open", n["id"], v1["version_id"])["ok"] and len(vw.opened) == 2   # opening again: no new download


def test_save_as_a_copy_adds_a_new_file_next_to_it(env, vw):
    env.fs.mkdir("/work", 0o755)
    n, (v2, v1) = two_versions(env, "/work/doc.txt")
    r = ask_w(env, vw, "copy", n["id"], v2["version_id"])
    assert r["ok"] and r["name"] == f"doc ({stamp(v2['mtime'])}).txt"
    c = env.meta.lookup("/work/" + r["name"])
    assert c["state"] == "staged" and get(env.fs, "/work/" + r["name"]) == b"two!"
    env.up.run_once()
    assert env.meta.lookup("/work/" + r["name"])["state"] == "uploaded"
    assert get(env.fs, "/work/doc.txt") == b"three" and len(env.meta.versions_of(n["id"])) == 2
    r2 = ask_w(env, vw, "copy", n["id"], v2["version_id"])     # same version again: a free name
    assert r2["name"] == f"doc ({stamp(v2['mtime'])}) 2.txt"


def test_a_big_version_reports_progress_while_it_downloads(env, vw):
    put(env.fs, "/big.bin", os.urandom(CHUNK_PLAIN * 20)); env.up.run_once()
    overwrite(env.fs, "/big.bin", b"small"); env.up.run_once()
    n = env.meta.lookup("/big.bin"); (v,) = env.meta.versions_of(n["id"])
    seen = []
    real = vw._write
    vw._write = lambda res: (seen.append(dict(res)), real(res))
    import tgdrive.versioner as V
    V.BLOCK, old = CHUNK_PLAIN, V.BLOCK
    try:
        ask_w(env, vw, "open", n["id"], v["version_id"])
    finally:
        V.BLOCK = old
    assert any(not s["done"] and 0 < s["sent"] <= s["total"] for s in seen) and seen[-1]["done"]


def test_copy_names():
    t = time.mktime((2026, 11, 29, 14, 32, 0, 0, 0, -1))
    assert stamp(t) == "29 nov 14.32"
    assert copy_name("report.pdf", t, set()) == "report (29 nov 14.32).pdf"
    assert copy_name("report.pdf", t, {"report (29 nov 14.32).pdf"}) == "report (29 nov 14.32) 2.pdf"
    assert copy_name("Makefile", t, ()) == "Makefile (29 nov 14.32)"
    assert copy_name(".bashrc", t, ()) == ".bashrc (29 nov 14.32)"


def test_finder_flag_and_the_show_versions_call(env):
    from tgdrive.fpserver import FpServer
    shown = []
    srv = FpServer(env.meta, env.cache, env.master, "/tmp/unused.sock", fs=env.fs, show_versions=shown.append)
    put(env.fs, "/a.txt", b"1"); env.up.run_once()
    n = env.meta.lookup("/a.txt")
    assert "versions" not in srv.item(n)
    overwrite(env.fs, "/a.txt", b"2"); env.up.run_once()
    assert srv.item(env.meta.lookup("/a.txt"))["versions"] is True
    assert srv.handle({"op": "show_versions", "id": n["id"]})[0] == {"ok": True} and shown == [n["id"]]
    assert srv.handle({"op": "show_versions", "id": 9999})[0]["ok"] is False
    assert srv.handle({"op": "show_versions", "id": "x"})[0]["ok"] is False

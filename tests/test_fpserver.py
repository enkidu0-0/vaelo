"""The File Provider socket server, tested with real sockets and a fake Telegram."""
import json
import os
import socket

import pytest

from tgdrive import config, crypto
from tgdrive.cache import ChunkCache
from tgdrive.config import CHUNK_ENC, CHUNK_PLAIN
from tgdrive.fpserver import FpServer, MAX_READ
from tgdrive.fs import TgDrive
from tgdrive.meta import Meta, ROOT_ID
from tgdrive.uploader import Uploader, WriteTracker
from tests.fake import FakeTelegram
from tests.test_fs_write import put, get


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "PART_CHUNKS", 3)
    monkeypatch.setattr(config, "PART_BYTES", 3 * CHUNK_ENC)
    master = crypto.new_key()
    meta, tg, tracker = Meta(tmp_path / "d.db"), FakeTelegram(), WriteTracker()
    (tmp_path / "staging").mkdir(); (tmp_path / "local").mkdir()
    cache = ChunkCache(tmp_path / "cache", tg, 10**9, prefetch=0, parts_lookup=meta.parts_of)
    fs = TgDrive(meta, cache, master, tmp_path / "staging", tmp_path / "local", tracker)
    up = Uploader(meta, tg, master, tracker, tmp_path / "staging", quiet=0.0)
    import tempfile
    sock = os.path.join(tempfile.mkdtemp(prefix="fp", dir="/tmp"), "s.sock")      # AF_UNIX paths are limited to ~104 bytes: pytest's are longer
    srv = FpServer(meta, cache, master, sock, fs=fs)
    srv.start(); assert srv.ready.wait(5)

    class E: pass
    e = E(); e.fs, e.meta, e.tg, e.up, e.srv, e.sock = fs, meta, tg, up, srv, str(sock)
    yield e
    srv.stop()


def ask(env, req, raw=None, data=None):
    c = socket.socket(socket.AF_UNIX); c.settimeout(10); c.connect(env.sock)
    if data is not None:
        req = dict(req, bytes=len(data))
    c.sendall((raw if raw is not None else json.dumps(req).encode() + b"\n") + (data or b""))
    buf = b""
    while b"\n" not in buf:
        d = c.recv(65536)
        if not d: break
        buf += d
    head_line, _, rest = buf.partition(b"\n")
    head = json.loads(head_line)
    n = head.get("bytes", 0)
    while len(rest) < n:
        d = c.recv(65536)
        if not d: break
        rest += d
    c.close()
    return head, rest


def drain(up):
    while up.run_once():
        pass


def test_ping_and_unknown_and_garbage_requests(env):
    assert ask(env, {"op": "ping"})[0] == {"ok": True, "v": 1}
    assert ask(env, {"op": "nope"})[0] == {"ok": False, "error": "badrequest"}
    assert ask(env, None, raw=b"this is not json\n")[0] == {"ok": False, "error": "badrequest"}
    assert ask(env, None, raw=b"[1,2,3]\n")[0]["ok"] is False
    assert ask(env, {"op": "ping"})[0]["ok"]                      # the server survived all of that


def test_list_shows_folders_and_files_and_hides_junk(env):
    env.fs.mkdir("/Client Work", 0o755); env.fs.mkdir("/Client Work/Selects", 0o755)
    put(env.fs, "/Client Work/notes.txt", b"hello"); put(env.fs, "/Client Work/.DS_Store", b"junk"); put(env.fs, "/Client Work/._notes.txt", b"junk")
    root = ask(env, {"op": "list", "id": ROOT_ID})[0]
    assert [i["name"] for i in root["items"]] == ["Client Work"] and root["items"][0]["dir"] is True and root["items"][0]["parent"] == 1
    cw = root["items"][0]["id"]
    inner = ask(env, {"op": "list", "id": cw})[0]["items"]
    assert sorted(i["name"] for i in inner) == ["Selects", "notes.txt"]          # no .DS_Store, no ._ files
    notes = [i for i in inner if i["name"] == "notes.txt"][0]
    assert notes["size"] == 5 and notes["dir"] is False and notes["parent"] == cw and isinstance(notes["mtime"], float)
    assert ask(env, {"op": "stat", "id": notes["id"]})[0]["item"] == notes


def test_errors_for_missing_wrong_kind_and_bad_ids(env):
    put(env.fs, "/f.txt", b"x"); fid = env.meta.lookup("/f.txt")["id"]
    assert ask(env, {"op": "list", "id": 99999})[0]["error"] == "notfound"
    assert ask(env, {"op": "list", "id": fid})[0]["error"] == "badrequest"        # a file is not a folder
    assert ask(env, {"op": "stat", "id": "1"})[0]["error"] == "badrequest"
    assert ask(env, {"op": "read", "id": ROOT_ID, "offset": 0, "length": 5})[0]["error"] == "badrequest"
    assert ask(env, {"op": "read", "id": fid, "offset": -1, "length": 5})[0]["error"] == "badrequest"
    env.fs.unlink("/f.txt")
    assert ask(env, {"op": "stat", "id": fid})[0]["item"]["trashed"] is True      # still describable (Finder's Trash window)...
    assert ask(env, {"op": "read", "id": fid, "offset": 0, "length": 5})[0]["error"] == "notfound"   # ...but not readable


def test_reads_of_staged_and_uploaded_files_are_identical_and_clipped(env):
    data = os.urandom(300_000)
    put(env.fs, "/a.bin", data); aid = env.meta.lookup("/a.bin")["id"]
    assert env.meta.get(aid)["state"] == "staged"                                   # not uploaded yet: served from staging
    head, body = ask(env, {"op": "read", "id": aid, "offset": 1000, "length": 5000})
    assert head["ok"] and head["bytes"] == 5000 and body == data[1000:6000]
    drain(env.up)
    assert env.meta.get(aid)["state"] == "uploaded"                                 # now served through the cache
    for off, ln in [(0, 100), (CHUNK_PLAIN - 5, 10), (299_990, 500), (300_000, 10), (400_000, 10)]:
        head, body = ask(env, {"op": "read", "id": aid, "offset": off, "length": ln})
        assert head["ok"] and body == data[off:off + ln], (off, ln)                 # past the end = empty, never an error
    big = ask(env, {"op": "read", "id": aid, "offset": 0, "length": 10**9})[1]
    assert big == data[:MAX_READ] and len(big) == 300_000


def test_a_multipart_file_reads_across_part_boundaries(env):
    data = os.urandom(10 * CHUNK_PLAIN + 777)                                       # 11 chunks, 3 per part -> 4 parts
    put(env.fs, "/big.bin", data, piece=1 << 20); drain(env.up)
    nid = env.meta.lookup("/big.bin")["id"]
    assert len(env.meta.parts_of(nid)) == 4
    for off in (3 * CHUNK_PLAIN - 20, 6 * CHUNK_PLAIN - 1, 0, len(data) - 50):
        head, body = ask(env, {"op": "read", "id": nid, "offset": off, "length": CHUNK_PLAIN + 40})
        assert body == data[off:off + CHUNK_PLAIN + 40]


def test_anchor_changes_when_the_drive_changes(env):
    a1 = ask(env, {"op": "anchor"})[0]["anchor"]
    assert ask(env, {"op": "anchor"})[0]["anchor"] == a1                            # stable while nothing changes
    put(env.fs, "/new.txt", b"x")
    a2 = ask(env, {"op": "anchor"})[0]["anchor"]
    assert a2 != a1 and ask(env, {"op": "list", "id": ROOT_ID})[0]["anchor"] == a2


def test_version_changes_when_content_changes(env):
    put(env.fs, "/v.txt", b"one"); drain(env.up)
    v1 = ask(env, {"op": "stat", "id": env.meta.lookup("/v.txt")["id"]})[0]["item"]["ver"]
    fh = env.fs.open("/v.txt", os.O_WRONLY); env.fs.truncate("/v.txt", 0, fh); env.fs.write("/v.txt", b"two!", 0, fh); env.fs.release("/v.txt", fh)
    drain(env.up)
    v2 = ask(env, {"op": "stat", "id": env.meta.lookup("/v.txt")["id"]})[0]["item"]["ver"]
    assert v1 != v2


def test_many_parallel_clients(env):
    import threading
    put(env.fs, "/p.txt", b"p" * 1000); pid = env.meta.lookup("/p.txt")["id"]; drain(env.up)
    results = []
    def worker():
        for _ in range(10):
            results.append(ask(env, {"op": "read", "id": pid, "offset": 0, "length": 1000})[1] == b"p" * 1000)
    ts = [threading.Thread(target=worker) for _ in range(8)]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert len(results) == 80 and all(results)


# ---------- changes to the tree (stage 1: folders, rename/move, delete) ----------
def test_mkdir_rename_move_and_delete(env):
    r = ask(env, {"op": "mkdir", "parent": ROOT_ID, "name": "Docs"})[0]
    assert r["ok"] and r["item"]["dir"] and r["item"]["name"] == "Docs"
    docs = r["item"]["id"]
    assert ask(env, {"op": "mkdir", "parent": ROOT_ID, "name": "Docs"})[0] == {"ok": False, "error": "exists"}
    assert ask(env, {"op": "mkdir", "parent": 9999, "name": "x"})[0]["error"] == "notfound"
    assert ask(env, {"op": "mkdir", "parent": ROOT_ID, "name": "a/b"})[0]["error"] == "badrequest"
    put(env.fs, "/a.txt", b"hello")
    fid = env.meta.lookup("/a.txt")["id"]
    r = ask(env, {"op": "rename", "id": fid, "parent": docs, "name": "b.txt"})[0]          # move + rename at once
    assert r["ok"] and r["item"]["parent"] == docs and r["item"]["name"] == "b.txt"
    assert get(env.fs, "/Docs/b.txt") == b"hello"
    assert ask(env, {"op": "rename", "id": docs, "parent": docs, "name": "inside"})[0]["ok"] is False   # folder into itself
    assert ask(env, {"op": "rename", "id": 1, "parent": docs, "name": "root"})[0]["error"] == "badrequest"
    assert ask(env, {"op": "delete", "id": docs})[0] == {"ok": True}                      # whole folder to the trash
    names = [i["name"] for i in ask(env, {"op": "list", "id": ROOT_ID})[0]["items"]]
    assert "Docs" not in names and env.meta.get(fid)["deleted_at"] is not None             # file went with it, recoverable
    assert ask(env, {"op": "delete", "id": docs})[0] == {"ok": True}                       # already in the trash: nothing to do
    assert ask(env, {"op": "delete", "id": 424242})[0]["error"] == "notfound"
    assert ask(env, {"op": "delete", "id": 1})[0]["error"] == "badrequest"


def test_changes_move_the_anchor_and_junk_is_deleted_for_good(env):
    a0 = ask(env, {"op": "anchor"})[0]["anchor"]
    ask(env, {"op": "mkdir", "parent": ROOT_ID, "name": "X"})
    assert ask(env, {"op": "anchor"})[0]["anchor"] != a0
    put(env.fs, "/.DS_Store", b"j")
    jid = env.meta.lookup("/.DS_Store")["id"]
    assert env.meta.get(jid)["state"] == "local"
    assert ask(env, {"op": "delete", "id": jid})[0]["ok"]
    assert env.meta.get(jid) is None                                                        # never in Telegram, so gone


def test_rename_over_an_existing_file_trashes_it(env):
    put(env.fs, "/one", b"1"); put(env.fs, "/two", b"2")
    one, two = env.meta.lookup("/one")["id"], env.meta.lookup("/two")["id"]
    assert ask(env, {"op": "rename", "id": one, "parent": ROOT_ID, "name": "two"})[0]["ok"]
    assert env.meta.get(two)["deleted_at"] is not None


def test_trash_listing_restore_and_nested_listing(env):
    env.fs.mkdir("/Dir", 0o755); put(env.fs, "/Dir/in.txt", b"x"); put(env.fs, "/solo.txt", b"s")
    d, solo = env.meta.lookup("/Dir")["id"], env.meta.lookup("/solo.txt")["id"]
    assert ask(env, {"op": "delete", "id": d})[0]["ok"] and ask(env, {"op": "delete", "id": solo})[0]["ok"]
    tops = ask(env, {"op": "trash_list"})[0]["items"]
    assert sorted(i["name"] for i in tops) == ["Dir", "solo.txt"] and all(i["trashed"] for i in tops)
    inner = ask(env, {"op": "list", "id": d})[0]["items"]                  # a trashed folder can still be opened
    assert [i["name"] for i in inner] == ["in.txt"] and not inner[0]["trashed"]
    assert ask(env, {"op": "stat", "id": solo})[0]["item"]["trashed"] is True
    assert ask(env, {"op": "delete", "id": solo})[0] == {"ok": True}      # deleting what is already trashed changes nothing
    r = ask(env, {"op": "restore", "id": d})[0]
    assert r["ok"] and r["item"]["name"] == "Dir" and "trashed" not in r["item"]
    assert [i["name"] for i in ask(env, {"op": "list", "id": d})[0]["items"]] == ["in.txt"]
    assert [i["name"] for i in ask(env, {"op": "trash_list"})[0]["items"]] == ["solo.txt"]
    assert ask(env, {"op": "restore", "id": 99999})[0]["error"] == "notfound"


# ---------- stage 2: file contents coming in ----------
def put_file(env, content: bytes, piece=1000, **target):
    tok = ask(env, {"op": "put_begin"})[0]["token"]
    for off in range(0, len(content), piece):
        assert ask(env, {"op": "put_chunk", "token": tok, "offset": off}, data=content[off:off + piece])[0]["ok"]
    return ask(env, {"op": "put_commit", "token": tok, "size": len(content), **target})[0], tok


def test_put_creates_a_file_that_reads_back_and_uploads(env):
    data = os.urandom(5555) + b"\n" + os.urandom(2000)                   # includes a newline byte inside the payload
    r, _ = put_file(env, data, parent=ROOT_ID, name="new.bin")
    assert r["ok"] and r["item"]["size"] == len(data) and not r["item"]["dir"]
    fid = r["item"]["id"]
    assert ask(env, {"op": "read", "id": fid, "offset": 0, "length": 10**6})[1] == data      # served from staging
    assert get(env.fs, "/new.bin") == data                                                   # the FUSE drive sees it too
    drain(env.up)
    assert env.meta.get(fid)["state"] == "uploaded"
    assert ask(env, {"op": "read", "id": fid, "offset": 100, "length": 50})[1] == data[100:150]   # now through Telegram
    assert not os.listdir(os.path.join(env.fs.staging_dir, "incoming"))                      # no side files left behind


def test_put_replaces_the_content_of_an_uploaded_file(env):
    put(env.fs, "/doc.txt", b"version one"); drain(env.up)
    fid = env.meta.lookup("/doc.txt")["id"]
    v1 = ask(env, {"op": "stat", "id": fid})[0]["item"]["ver"]
    r, _ = put_file(env, b"version two is longer", id=fid)
    assert r["ok"] and r["item"]["size"] == 21 and r["item"]["ver"] != v1
    assert ask(env, {"op": "read", "id": fid, "offset": 0, "length": 99})[1] == b"version two is longer"
    drain(env.up)
    assert get(env.fs, "/doc.txt") == b"version two is longer" and env.meta.get(fid)["state"] == "uploaded"


def test_put_name_clash_replace_flag_and_errors(env):
    put(env.fs, "/a.txt", b"old")
    assert put_file(env, b"x", parent=ROOT_ID, name="a.txt")[0]["error"] == "exists"
    r, _ = put_file(env, b"fresh", parent=ROOT_ID, name="a.txt", replace=True)
    assert r["ok"] and get(env.fs, "/a.txt") == b"fresh"
    env.fs.mkdir("/dir", 0o755)
    assert put_file(env, b"x", parent=ROOT_ID, name="dir", replace=True)[0]["error"] == "exists"      # never over a folder
    tok = ask(env, {"op": "put_begin"})[0]["token"]
    ask(env, {"op": "put_chunk", "token": tok, "offset": 0}, data=b"abc")
    assert ask(env, {"op": "put_commit", "token": tok, "size": 99, "parent": ROOT_ID, "name": "w"})[0]["error"] == "badrequest"   # wrong size
    assert ask(env, {"op": "put_commit", "token": "0" * 32, "size": 0, "parent": ROOT_ID, "name": "w"})[0]["error"] == "notfound"
    assert ask(env, {"op": "put_chunk", "token": "../../etc", "offset": 0}, data=b"x")[0]["error"] == "notfound"   # no path tricks
    assert ask(env, {"op": "put_abort", "token": tok})[0]["ok"]
    assert ask(env, {"op": "put_abort", "token": tok})[0]["error"] == "notfound"
    assert ask(env, {"op": "put_chunk", "bytes": 5}, raw=b'{"op":"ping","bytes":5}\nabcde')[0]["error"] == "badrequest"   # only put_chunk carries bytes
    assert put_file(env, b"x", parent=424242, name="orphan")[0]["error"] == "notfound"


def test_put_empty_file_and_junk_and_too_big(env, monkeypatch):
    r, _ = put_file(env, b"", parent=ROOT_ID, name="empty.txt")
    assert r["ok"] and r["item"]["size"] == 0
    drain(env.up); assert env.meta.get(r["item"]["id"])["state"] == "uploaded"
    j, _ = put_file(env, b"junk", parent=ROOT_ID, name=".DS_Store")
    assert j["ok"] and env.meta.get(j["item"]["id"])["state"] == "local"                     # never uploaded
    monkeypatch.setattr(env.fs, "size_limit", 100)
    assert put_file(env, b"y" * 500, parent=ROOT_ID, name="big.bin")[0]["error"] == "toobig"


def test_abandoned_transfers_are_swept_and_never_appear(env):
    tok = ask(env, {"op": "put_begin"})[0]["token"]
    ask(env, {"op": "put_chunk", "token": tok, "offset": 0}, data=b"half a file")
    assert [i["name"] for i in ask(env, {"op": "list", "id": ROOT_ID})[0]["items"]] == []   # not visible
    p = os.path.join(env.fs.staging_dir, "incoming", tok)
    os.utime(p, (1, 1))                                                                     # pretend it is ancient
    ask(env, {"op": "put_begin"})                                                           # any new transfer sweeps
    assert not os.path.exists(p)


# ---------- the change feed (native drive working set) ----------
def test_change_feed_reports_updates_trash_and_hard_deletes(env):
    s0 = ask(env, {"op": "seq"})[0]["seq"]
    put(env.fs, "/a.txt", b"one"); env.fs.mkdir("/d", 0o755); put(env.fs, "/.DS_Store", b"junk")
    r = ask(env, {"op": "changes", "since": s0})[0]
    names = sorted(i["name"] for i in r["items"])
    assert names == ["a.txt", "d"] and r["more"] is False and r["seq"] > s0
    fid = env.meta.lookup("/a.txt")["id"]
    v_before = ask(env, {"op": "stat", "id": fid})[0]["item"]["ver"]
    s1 = r["seq"]
    drain(env.up)                                                   # upload finishes: state changes, content version must NOT
    r = ask(env, {"op": "changes", "since": s1})[0]
    upd = [i for i in r["items"] if i["id"] == fid][0]
    assert upd["state"] == "uploaded" and upd["ver"] == v_before
    s2 = r["seq"]
    ask(env, {"op": "delete", "id": fid})
    r = ask(env, {"op": "changes", "since": s2})[0]
    assert [i for i in r["items"] if i["id"] == fid][0]["trashed"] is True
    s3 = r["seq"]
    env.meta.hard_delete(fid)                                       # "free up space": gone for good
    r = ask(env, {"op": "changes", "since": s3})[0]
    assert fid in r["gone"]
    assert ask(env, {"op": "changes", "since": r["seq"]})[0]["items"] == []
    assert ask(env, {"op": "changes", "since": -1})[0]["error"] == "badrequest"


def test_content_version_changes_only_when_bytes_change(env):
    put(env.fs, "/v.txt", b"1"); drain(env.up)
    fid = env.meta.lookup("/v.txt")["id"]
    v1 = ask(env, {"op": "stat", "id": fid})[0]["item"]["ver"]
    ask(env, {"op": "rename", "id": fid, "parent": ROOT_ID, "name": "w.txt"})
    assert ask(env, {"op": "stat", "id": fid})[0]["item"]["ver"] == v1           # a rename is not new content
    put_file(env, b"new bytes", id=fid)
    assert ask(env, {"op": "stat", "id": fid})[0]["item"]["ver"] != v1

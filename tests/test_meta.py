import errno
import sqlite3
import threading
import time

import pytest

from tgdrive.meta import Meta, ROOT_ID


@pytest.fixture
def m(tmp_path):
    x = Meta(tmp_path / "drive.db")
    yield x
    x.close()


def mkfile(m, parent, name, **kw):
    return m.create(parent, name, False, size=kw.pop("size", 10), **kw)


def test_root_exists_and_lookup(m):
    assert m.lookup("/")["id"] == ROOT_ID
    assert m.lookup("/nope") is None
    a = m.create(ROOT_ID, "Videos", True)
    f = mkfile(m, a["id"], "clip.mp4")
    assert m.lookup("/Videos/clip.mp4")["id"] == f["id"]
    assert m.lookup("/Videos/clip.mp4/x") is None            # a file has no children
    assert m.path_of(f["id"]) == "/Videos/clip.mp4"
    assert [c["name"] for c in m.children(a["id"])] == ["clip.mp4"]


@pytest.mark.parametrize("name", ["with space.txt", "emoji 🎬.mp4", "<b>bold", "ünïcode.pdf", "a'b\"c", "--drop table;"])
def test_odd_names(m, name):
    f = mkfile(m, ROOT_ID, name)
    assert m.lookup("/" + name)["id"] == f["id"]


@pytest.mark.parametrize("bad", ["", "a/b", ".", ".."])
def test_bad_names_refused(m, bad):
    with pytest.raises(ValueError):
        m.create(ROOT_ID, bad, False)


def test_duplicate_live_names_refused_but_trashed_name_is_free(m):
    f = mkfile(m, ROOT_ID, "a.txt")
    with pytest.raises(FileExistsError):
        mkfile(m, ROOT_ID, "a.txt")
    m.trash(f["id"])
    mkfile(m, ROOT_ID, "a.txt")                                # name is free again once the old one is in the trash
    assert m.lookup("/a.txt")["id"] != f["id"]


def test_create_in_bad_parent(m):
    f = mkfile(m, ROOT_ID, "f")
    with pytest.raises(NotADirectoryError):
        m.create(f["id"], "x", False)
    with pytest.raises(FileNotFoundError):
        m.create(9999, "x", False)


def test_rename_and_move(m):
    d1, d2 = m.create(ROOT_ID, "d1", True), m.create(ROOT_ID, "d2", True)
    f = mkfile(m, d1["id"], "a.txt")
    m.rename(f["id"], d2["id"], "b.txt")
    assert m.lookup("/d1/a.txt") is None and m.lookup("/d2/b.txt")["id"] == f["id"]
    m.rename(d2["id"], ROOT_ID, "renamed")                      # folder rename keeps children
    assert m.lookup("/renamed/b.txt")["id"] == f["id"]


def test_rename_over_existing_file_trashes_the_old_one(m):
    a, b = mkfile(m, ROOT_ID, "a"), mkfile(m, ROOT_ID, "b")
    m.rename(a["id"], ROOT_ID, "b")
    assert m.lookup("/b")["id"] == a["id"]
    assert [t["id"] for t in m.trash_list()] == [b["id"]]


def test_rename_over_nonempty_folder_and_into_itself(m):
    d, e = m.create(ROOT_ID, "d", True), m.create(ROOT_ID, "e", True)
    mkfile(m, e["id"], "x")
    with pytest.raises(OSError) as ei:
        m.rename(d["id"], ROOT_ID, "e")
    assert ei.value.errno == errno.ENOTEMPTY
    sub = m.create(d["id"], "sub", True)
    for target in (d["id"], sub["id"]):
        with pytest.raises(OSError) as ei:
            m.rename(d["id"], target, "loop")
        assert ei.value.errno == errno.EINVAL


def test_trash_folder_hides_children_and_restore_brings_them_back(m):
    d = m.create(ROOT_ID, "d", True)
    sub = m.create(d["id"], "sub", True)
    f = mkfile(m, sub["id"], "f.txt")
    other = mkfile(m, ROOT_ID, "other.txt")
    m.trash(d["id"])
    assert m.lookup("/d") is None and m.lookup("/d/sub/f.txt") is None
    assert [c["name"] for c in m.children(ROOT_ID)] == ["other.txt"]
    top = m.trash_list()
    assert [t["name"] for t in top] == ["d"]                    # folder listed once, not every child
    m.restore(d["id"])
    assert m.lookup("/d/sub/f.txt")["id"] == f["id"]
    assert m.trash_list() == [] and m.lookup("/other.txt")["id"] == other["id"]


def test_restore_when_name_taken_or_parent_gone(m):
    d = m.create(ROOT_ID, "d", True)
    f = mkfile(m, d["id"], "a.txt")
    m.trash(f["id"])
    mkfile(m, d["id"], "a.txt")                                 # someone took the name meanwhile
    r = m.restore(f["id"])
    assert r["name"] == "a (restored).txt" and m.lookup("/d/a (restored).txt")
    g = mkfile(m, d["id"], "g.txt")
    m.trash(g["id"])
    m.trash(d["id"])                                            # parent trashed later (different time)
    assert m.restore(g["id"])["parent_id"] == ROOT_ID           # parent is gone -> goes to the root


def test_cannot_trash_root_and_hard_delete_only_trashed(m):
    with pytest.raises(PermissionError):
        m.trash(ROOT_ID)
    f = mkfile(m, ROOT_ID, "f")
    with pytest.raises(PermissionError):
        m.hard_delete(f["id"])
    m.trash(f["id"])
    m.hard_delete(f["id"])
    assert m.get(f["id"]) is None


def test_purge_candidates_by_age(m):
    f = mkfile(m, ROOT_ID, "f", msg_id=42)
    m.trash(f["id"])
    assert m.purge_candidates(3600) == []
    assert [c["msg_id"] for c in m.purge_candidates(-1)] == [42]


def test_generation_bumps_on_every_write(m):
    f = mkfile(m, ROOT_ID, "f", state="staged")
    g0 = m.get(f["id"])["generation"]
    assert m.touch_write(f["id"], 5) == g0 + 1
    assert m.touch_write(f["id"], 9) == g0 + 2
    assert m.get(f["id"])["size"] == 9


def test_pending_uploads_skips_empty_trashed_and_uploaded(m):
    a = mkfile(m, ROOT_ID, "a", state="staged", size=5)
    mkfile(m, ROOT_ID, "empty", state="staged", size=0)         # zero-byte rule: never uploaded
    mkfile(m, ROOT_ID, "done", state="uploaded")
    c = mkfile(m, ROOT_ID, "c", state="uploading", size=7)
    t = mkfile(m, ROOT_ID, "t", state="staged", size=3)
    m.trash(t["id"])
    assert [p["id"] for p in m.pending_uploads()] == [a["id"], c["id"]]


def test_old_versions_and_kv(m):
    m.add_old_version(7); m.add_old_version(7)
    assert m.old_versions_older_than(-1) == [7] and m.old_versions_older_than(3600) == []
    m.forget_old_version(7)
    assert m.old_versions_older_than(-1) == []
    assert m.kv_get("x", "d") == "d"
    m.kv_set("x", "1"); m.kv_set("x", "2")
    assert m.kv_get("x") == "2"


def test_unknown_fields_refused(m):
    with pytest.raises(ValueError):
        m.create(ROOT_ID, "f", False, bogus=1)
    f = mkfile(m, ROOT_ID, "f")
    with pytest.raises(ValueError):
        m.update(f["id"], deleted_at=1)                         # trash state only changes through trash()/restore()


def test_changes_from_another_connection_are_visible_at_once(tmp_path):
    a, b = Meta(tmp_path / "d.db"), Meta(tmp_path / "d.db")     # daemon + CLI both open the file
    f = mkfile(a, ROOT_ID, "f")
    assert b.lookup("/f")["id"] == f["id"]
    b.trash(f["id"])
    assert a.lookup("/f") is None


def test_backup_snapshot(m, tmp_path):
    mkfile(m, ROOT_ID, "kept")
    m.backup_to(tmp_path / "snap.db")
    copy = Meta(tmp_path / "snap.db")
    assert copy.lookup("/kept") is not None
    copy.close()


def test_threads_can_use_it_concurrently(m):
    errs = []
    def work(k):
        try:
            for i in range(50):
                f = mkfile(m, ROOT_ID, f"t{k}-{i}")
                m.touch_write(f["id"], i)
        except Exception as e:
            errs.append(e)
    ts = [threading.Thread(target=work, args=(k,)) for k in range(6)]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert not errs and len(m.children(ROOT_ID)) == 300

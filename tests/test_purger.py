import json
import os

import pytest

from tgdrive.meta import Meta, ROOT_ID
from tgdrive.purger import Purger


class Bridge:
    def __init__(self): self.deleted, self.fail = [], False
    def delete(self, ids):
        if self.fail: raise ConnectionError("injected")
        self.deleted.extend(ids)


class Cache:
    def __init__(self): self.dropped = []
    def drop(self, m): self.dropped.append(m)


@pytest.fixture
def env(tmp_path):
    meta, bridge, cache = Meta(tmp_path / "d.db"), Bridge(), Cache()
    p = Purger(meta, bridge, cache, tmp_path / "req.json", tmp_path / "res.json")
    return meta, bridge, cache, p, tmp_path


def up(meta, name, msg, size=10, parent=ROOT_ID):
    return meta.create(parent, name, False, size=size, state="uploaded", msg_id=msg)["id"]


def test_nothing_happens_without_a_request(env):
    meta, bridge, _, p, _ = env
    n = up(meta, "a", 1); meta.trash(n)
    assert p.tick() is False and bridge.deleted == [] and meta.trash_list()


def test_purge_all_deletes_trash_from_telegram_cache_and_db_but_not_live_files(env):
    meta, bridge, cache, p, tmp = env
    live, gone = up(meta, "live", 1), up(meta, "gone", 2, size=30)
    meta.trash(gone)
    (tmp / "req.json").write_text(json.dumps({"id": "r1"}))
    assert p.tick() is True
    res = json.loads((tmp / "res.json").read_text())
    assert res == dict(id="r1", ok=True, files=1, bytes=30, old_versions=0, error="")
    assert bridge.deleted == [2] and cache.dropped == [2]
    assert meta.trash_list() == [] and meta.get(live)["msg_id"] == 1 and not (tmp / "req.json").exists()


def test_purge_selected_ids_only_and_folders_with_children(env):
    meta, bridge, _, p, tmp = env
    d = meta.create(ROOT_ID, "dir", True)["id"]
    a, b = up(meta, "a", 11, parent=d), up(meta, "b", 12, parent=d)
    other = up(meta, "other", 13)
    meta.trash(d); meta.trash(other)
    (tmp / "req.json").write_text(json.dumps({"id": "r2", "ids": [d]}))
    p.tick()
    assert sorted(bridge.deleted) == [11, 12]                       # the folder's files, not "other"
    assert [t["id"] for t in meta.trash_list()] == [other]


def test_telegram_failure_keeps_everything_so_it_can_be_retried(env):
    meta, bridge, cache, p, tmp = env
    n = up(meta, "a", 5); meta.trash(n)
    bridge.fail = True
    (tmp / "req.json").write_text(json.dumps({"id": "r3"}))
    p.tick()
    res = json.loads((tmp / "res.json").read_text())
    assert res["ok"] is False and "nothing was lost" in res["error"]
    assert [t["id"] for t in meta.trash_list()] == [n] and cache.dropped == []
    bridge.fail = False
    (tmp / "req.json").write_text(json.dumps({"id": "r4"}))
    p.tick()
    assert json.loads((tmp / "res.json").read_text())["ok"] is True and meta.trash_list() == []


def test_staged_local_copy_of_a_trashed_file_is_removed_too(env):
    meta, bridge, _, p, tmp = env
    f = tmp / "x.stage"; f.write_bytes(b"data")
    n = meta.create(ROOT_ID, "never-uploaded", False, size=4, state="staged", staging=str(f))["id"]
    meta.trash(n)
    (tmp / "req.json").write_text("{}")
    p.tick()
    assert not f.exists() and bridge.deleted == [] and meta.trash_list() == []


def test_old_versions_older_than_30_days_go_with_a_full_purge(env):
    meta, bridge, _, p, tmp = env
    meta.add_old_version(900)
    meta._db.execute("UPDATE old_versions SET replaced_at=replaced_at-?", (40 * 86400,))
    meta.add_old_version(901)                                       # recent: stays
    (tmp / "req.json").write_text("{}")
    p.tick()
    assert bridge.deleted == [900] and meta.old_versions_older_than(0) == [901]


def test_trash_totals(env):
    meta, *_ = env
    a, b = up(meta, "a", 1, size=5), up(meta, "b", 2, size=7)
    assert meta.trash_totals() == (0, 0)
    meta.trash(a); meta.trash(b)
    assert meta.trash_totals() == (2, 12)

"""Import from Telegram: plain (unencrypted) files, the worker, and what editing or deleting them does."""
import json
import os
import time
from types import SimpleNamespace

import pytest
from telethon.errors import FloodWaitError, RPCError

from tgdrive import crypto, importer
from tgdrive.cache import ChunkCache
from tgdrive.config import CHUNK_ENC
from tgdrive.importer import Importer, ROOT_NAME, chat_id, file_name, safe_name
from tgdrive.meta import Meta

WHEN = time.mktime((2025, 3, 4, 14, 22, 0, 0, 0, -1))


class Store:
    """Messages in our group: msg_id -> bytes, served in chunks like the bridge does."""
    def __init__(self):
        self.msgs, self.next = {}, 1000

    def add(self, data):
        self.next += 1
        self.msgs[self.next] = data
        return self.next

    def read_enc_chunk(self, msg_id, idx):
        return self.msgs[msg_id][idx * CHUNK_ENC:(idx + 1) * CHUNK_ENC]


class FakeSources:
    def __init__(self, store, chats):
        self.store, self.chats = store, chats          # chats: key -> {message id: (name, bytes, filter)}
        self.forwards, self.fail, self.raise_next = [], set(), []

    def sources(self):
        return [{"key": k, "name": k, "kind": "chat", "protected": False} for k in self.chats]

    def counts(self, key):
        return {t: sum(f in names for _, _, f in self.chats[key].values()) for t, names in importer.TYPES.items()}

    def page(self, key, filter_name, after):
        if self.raise_next:
            raise self.raise_next.pop(0)
        ids = sorted(i for i, (_, _, f) in self.chats[key].items() if f == filter_name and i > after)[:2]   # small pages
        return [{"id": i, "name": self.chats[key][i][0], "size": len(self.chats[key][i][1]), "date": WHEN, "protected": False}
                for i in ids]

    def forward(self, key, ids):
        self.forwards.append(ids)
        return [None if i in self.fail else {"msg_id": self.store.add(self.chats[key][i][1]), "size": len(self.chats[key][i][1])}
                for i in ids]


@pytest.fixture
def env(tmp_path):
    meta, store = Meta(tmp_path / "d.db"), Store()
    big = os.urandom(CHUNK_ENC * 2 + 777)
    chats = {"self": {1: ("holiday.mp4", big, "video"), 2: ("holiday.mp4", b"second", "video"),
                      3: ("notes.txt", b"hello", "document")},
             "u:42:99": {7: ("a/b:c.pdf", b"pdf", "document")}}
    src = FakeSources(store, chats)
    paths = {n: str(tmp_path / n) for n in ("request", "result", "job", "status", "cancel")}
    imp = Importer(meta, src, paths["request"], paths["result"], paths["job"], paths["status"], paths["cancel"])
    cache = ChunkCache(tmp_path / "cache", store, 1 << 30, parts_lookup=meta.parts_of)
    yield SimpleNamespace(meta=meta, store=store, src=src, imp=imp, cache=cache, p=paths, big=big)
    cache.close()
    meta.close()


def run(env, job="j1", types=("photos", "videos", "documents", "audio"), keys=("self", "u:42:99")):
    names = {"self": "saved messages", "u:42:99": "Sam: work"}
    with open(env.p["job"], "w") as f:
        json.dump({"id": job, "sources": [{"key": k, "name": names[k]} for k in keys], "types": list(types)}, f)
    env.imp.tick()
    with open(env.p["status"]) as f:
        return json.load(f)


def node(env, *names):
    return env.meta.lookup("/".join([ROOT_NAME, *names]))


def read(env, n):
    return env.cache.read(n, None, 0, n["size"])


def test_import_makes_folders_names_and_plain_files(env):
    st = run(env)
    assert (st["state"], st["imported"], st["skipped"], st["failed"], st["total"]) == ("done", 4, 0, 0, 4)
    first = node(env, "Saved Messages", "2025", "holiday.mp4")
    assert first["key_wrapped"] is None and first["state"] == "uploaded" and first["mtime"] == WHEN
    assert read(env, first) == env.big
    assert read(env, node(env, "Saved Messages", "2025", "holiday 2.mp4")) == b"second"
    assert read(env, node(env, "Sam- work", "2025", "a-b-c.pdf")) == b"pdf"
    assert not os.path.exists(env.p["job"])
    assert env.meta.pending_uploads() == []                       # nothing to upload: it is already in Telegram


def test_plain_ranges_cross_chunk_edges(env):
    run(env)
    n = node(env, "Saved Messages", "2025", "holiday.mp4")
    for off, ln in [(0, 10), (CHUNK_ENC - 5, 10), (CHUNK_ENC, CHUNK_ENC), (len(env.big) - 3, 100), (5, len(env.big))]:
        assert env.cache.read(n, None, off, ln) == env.big[off:off + ln]


def test_importing_again_skips_and_brings_back_a_deleted_file(env):
    run(env)
    forwards = len(env.src.forwards)
    st = run(env, job="j2")
    assert (st["imported"], st["skipped"]) == (0, 4) and len(env.src.forwards) == forwards
    env.meta.trash(node(env, "Saved Messages", "2025", "notes.txt")["id"])
    st = run(env, job="j3")
    assert (st["imported"], st["skipped"]) == (1, 3)
    assert node(env, "Saved Messages", "2025", "notes.txt") is not None


def test_only_the_chosen_types(env):
    st = run(env, types=["documents"])
    assert (st["imported"], st["total"]) == (2, 2) and node(env, "Saved Messages", "2025", "holiday.mp4") is None


def test_messages_telegram_will_not_copy_are_counted(env):
    env.src.fail = {3}
    st = run(env)
    assert (st["imported"], st["failed"]) == (3, 1)


def test_restart_mid_job_carries_on_and_counts_once(env):
    real = env.src.forward
    calls = []

    def stop_after_first(key, ids):
        out = real(key, ids)
        calls.append(1)
        env.imp.stop()                                            # the drive is closing
        return out
    env.src.forward = stop_after_first
    st = run(env)
    assert os.path.exists(env.p["job"]) and st["state"] == "running"
    env.src.forward = real
    env.imp = Importer(env.meta, env.src, env.p["request"], env.p["result"], env.p["job"], env.p["status"], env.p["cancel"])
    env.imp.tick()
    st = json.load(open(env.p["status"]))
    assert (st["state"], st["imported"], st["skipped"]) == ("done", 4, 0)
    assert sorted(i for batch in env.src.forwards for i in batch) == [1, 2, 3, 7]      # nothing copied twice


def test_stop_keeps_what_was_imported(env):
    real = env.src.forward

    def press_stop(key, ids):
        out = real(key, ids)
        open(env.p["cancel"], "w").close()
        return out
    env.src.forward = press_stop
    st = run(env)
    assert st["state"] == "stopped" and 0 < st["imported"] < 4
    assert not os.path.exists(env.p["job"]) and not os.path.exists(env.p["cancel"])
    assert node(env, "Saved Messages") is not None


def test_flood_wait_and_lost_connection_are_waited_out(env, monkeypatch):
    monkeypatch.setattr(importer, "NET_RETRY_S", 0.05)
    env.src.raise_next = [FloodWaitError(request=None, capture=0), ConnectionError()]
    st = run(env)
    assert (st["state"], st["imported"]) == ("done", 4)


def test_a_refused_chat_does_not_stop_the_others(env):
    real = env.src.page

    def refuse_self(key, filter_name, after):
        if key == "self":
            raise RPCError(request=None, message="CHANNEL_PRIVATE")
        return real(key, filter_name, after)
    env.src.page = refuse_self
    st = run(env)
    assert (st["state"], st["imported"], st["problems"]) == ("done", 1, ["saved messages"])


def test_a_file_in_the_way_of_the_folder(env):
    env.meta.create(1, ROOT_NAME, False, size=0, state="local")
    run(env)
    assert env.meta.lookup(f"{ROOT_NAME} 2/Saved Messages/2025/notes.txt") is not None


def test_editing_an_imported_file_encrypts_it_and_keeps_the_plain_copy_as_a_version(env):
    run(env)
    n = node(env, "Saved Messages", "2025", "notes.txt")
    plain_msg = n["msg_id"]
    gen = env.meta.touch_write(n["id"], 5)
    key, uid = crypto.new_key(), crypto.new_uid()
    master = os.urandom(32)
    ok, _ = env.meta.commit_upload(n["id"], gen, 5555, uid, crypto.wrap(master, key, uid))
    assert ok and env.meta.get(n["id"])["key_wrapped"]
    assert env.meta.old_versions_older_than(-1) == [plain_msg]
    v = env.meta.versions_of(n["id"])[0]
    assert not v["key_wrapped"] and env.cache.read(v, None, 0, v["size"]) == b"hello"
    assert env.meta.restore_version(n["id"], v["version_id"]) == ""
    back = env.meta.get(n["id"])
    assert back["key_wrapped"] is None and back["file_uid"] is None and back["msg_id"] == plain_msg
    assert env.meta.versions_of(n["id"])[0]["key_wrapped"]        # the encrypted one is the version now


def test_an_encrypted_file_is_never_returned_raw(env):
    with pytest.raises(crypto.InvalidTag):
        env.cache.read({"id": 1, "size": 10, "msg_id": 1, "file_uid": b"u", "key_wrapped": b"k"}, None, 0, 10)


def test_deleting_for_good_forgets_the_import_and_its_versions(env):
    run(env)
    n = node(env, "Saved Messages", "2025", "notes.txt")
    gen = env.meta.touch_write(n["id"], 5)
    env.meta.commit_upload(n["id"], gen, 5555, b"u" * 16, b"k")
    env.meta.trash(n["id"])
    env.meta.hard_delete(n["id"])
    new = env.meta.create(1, "unrelated.txt", False)              # may get the same id
    assert env.meta.versions_of(new["id"]) == []
    assert env.meta.imported_job(0, 3) is None


def test_requests_from_the_window(env):
    for op, extra, field in [("sources", {}, "sources"), ("counts", {"source": "self"}, "counts")]:
        with open(env.p["request"], "w") as f:
            json.dump({"id": "r1", "op": op, **extra}, f)
        env.imp.tick()
        res = json.load(open(env.p["result"]))
        assert res["ok"] and res["id"] == "r1" and res[field]


def test_names():
    assert safe_name("../.hidden", "x") == "-.hidden"
    assert safe_name("", "x") == "x" and safe_name("...", "x") == "x"
    assert len(safe_name("é" * 300 + ".pdf", "x").encode()) <= 200 and safe_name("é" * 300 + ".pdf", "x").endswith(".pdf")
    assert [chat_id(k) for k in ("self", "u:5:1", "g:5", "c:5:1")] == [0, 5, -5, -(10 ** 12 + 5)]


def test_names_for_files_without_one():
    import datetime
    date = datetime.datetime.fromtimestamp(WHEN, datetime.timezone.utc)

    def m(**kw):
        base = dict(date=date, photo=None, voice=None, video_note=None, gif=None, video=None, audio=None,
                    file=SimpleNamespace(name=None, ext=".oga", title=None, performer=None))
        return SimpleNamespace(**{**base, **kw})
    assert file_name(m(photo=True)) == "Photo 2025-03-04 14.22.jpg"
    assert file_name(m(voice=True)) == "Voice 2025-03-04 14.22.oga"
    assert file_name(m(audio=True, file=SimpleNamespace(name=None, ext=".mp3", title="Song", performer="Band"))) == "Band - Song.mp3"
    assert file_name(m(file=SimpleNamespace(name="real.pdf", ext=".pdf", title=None, performer=None))) == "real.pdf"

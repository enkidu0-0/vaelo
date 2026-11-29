"""Files bigger than one Telegram upload are stored as several parts. PART_CHUNKS is shrunk to 3
chunks so a ~5 MB file needs several parts and the tests stay fast."""
import hashlib
import os
import random

import pytest

from tgdrive import config, crypto
from tgdrive.cache import ChunkCache
from tgdrive.config import CHUNK_ENC, CHUNK_PLAIN
from tgdrive.fs import TgDrive
from tgdrive.meta import Meta, ROOT_ID
from tgdrive.purger import Purger
from tgdrive.uploader import Uploader, WriteTracker
from tests.fake import FakeTelegram
from tests.test_fs_write import get, put

PC = 3                                                  # chunks per part in these tests


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "PART_CHUNKS", PC)
    monkeypatch.setattr(config, "PART_BYTES", PC * CHUNK_ENC)
    master = crypto.new_key()
    meta, tg, tracker = Meta(tmp_path / "d.db"), FakeTelegram(), WriteTracker()
    (tmp_path / "staging").mkdir(); (tmp_path / "local").mkdir()
    cache = ChunkCache(tmp_path / "cache", tg, 10**9, prefetch=4, parts_lookup=meta.parts_of)
    fs = TgDrive(meta, cache, master, tmp_path / "staging", tmp_path / "local", tracker)
    up = Uploader(meta, tg, master, tracker, tmp_path / "staging", quiet=0.0)

    class E: pass
    e = E(); e.fs, e.meta, e.tg, e.tracker, e.up, e.tmp, e.cache, e.master = fs, meta, tg, tracker, up, tmp_path, cache, master
    return e


def drain(up):
    while up.run_once():
        pass


def big(n_chunks_plain=10, extra=1234):
    return random.Random(7).randbytes(n_chunks_plain * CHUNK_PLAIN + extra)       # 11 encrypted chunks -> 4 parts


def test_big_file_is_split_and_reads_back_exactly(env):
    data = big(); put(env.fs, "/big.bin", data, piece=1 << 20)
    drain(env.up)
    n = env.meta.lookup("/big.bin")
    parts = env.meta.parts_of(n["id"])
    assert n["state"] == "uploaded" and len(parts) == 4 and n["msg_id"] == parts[0]["msg_id"]
    assert [p["first_chunk"] for p in parts] == [0, 3, 6, 9] and [p["n_chunks"] for p in parts] == [3, 3, 3, 2]
    assert all(len(env.tg.blobs[p["msg_id"]]) <= PC * CHUNK_ENC for p in parts)
    assert env.tg.range_names[0].endswith(".p0.bin") and env.meta.inflight_all() == []
    assert not os.listdir(env.tmp / "staging")                         # plaintext and encrypted temp files are gone
    env.cache.root.joinpath  # noqa - cache starts empty for the reads below
    assert hashlib.sha256(get(env.fs, "/big.bin")).digest() == hashlib.sha256(data).digest()
    rng = random.Random(3)
    fh = env.fs.open("/big.bin", os.O_RDONLY)
    for off, ln in [(3 * CHUNK_PLAIN - 10, 50), (6 * CHUNK_PLAIN - 1, CHUNK_PLAIN + 2), (len(data) - 7, 100)] + \
                   [(rng.randrange(len(data)), rng.randrange(1, 900_000)) for _ in range(20)]:
        assert env.fs.read("/big.bin", ln, off, fh) == data[off:off + ln]
    env.fs.release("/big.bin", fh)


def test_small_files_still_use_one_message(env):
    put(env.fs, "/small.txt", b"x" * 100_000)
    drain(env.up)
    n = env.meta.lookup("/small.txt")
    assert n["msg_id"] and env.meta.parts_of(n["id"]) == [] and env.meta.msg_ids_of(n["id"]) == [n["msg_id"]]
    assert get(env.fs, "/small.txt") == b"x" * 100_000


def test_resume_after_crash_uploads_only_missing_parts(env):
    data = big(); put(env.fs, "/big.bin", data, piece=1 << 20)
    calls = {"n": 0}
    real = env.tg.upload_source
    def flaky(*a, **k):
        calls["n"] += 1
        if calls["n"] == 3:
            raise ConnectionError("network dropped")
        return real(*a, **k)
    env.tg.upload_source = flaky
    env.up.run_once()                                                   # parts 1,2 ok, part 3 fails
    nid = env.meta.lookup("/big.bin")["id"]
    row = env.meta.inflight_get(nid)
    assert len(row["parts"]) == 2 and row["enc_path"] == ""                # no encrypted copy on disk (step 4)
    assert not [f for f in os.listdir(env.tmp / "staging") if f.endswith(".enc")]
    first_two = [p[0] for p in row["parts"]]
    # a restart: a NEW uploader makes parts 3 and 4 again from the plain file with the key saved in the row
    up2 = Uploader(env.meta, env.tg, env.master, env.tracker, env.tmp / "staging", quiet=0.0)
    up2.cleanup_temp()
    env.tg.upload_source = real
    before = len(env.tg.uploads)
    drain(up2)
    parts = env.meta.parts_of(nid)
    assert [p["msg_id"] for p in parts][:2] == first_two and len(env.tg.uploads) - before == 2   # only parts 3 and 4
    assert get(env.fs, "/big.bin") == data and env.meta.inflight_all() == []


def test_edit_during_upload_discards_and_deletes_parts(env):
    data = big(); put(env.fs, "/big.bin", data, piece=1 << 20)
    nid = env.meta.lookup("/big.bin")["id"]
    def edit():
        if len(env.tg.uploads) == 2:
            env.meta._db.execute("UPDATE nodes SET generation=generation+1 WHERE id=?", (nid,))
    env.tg.during_upload = edit
    env.up.run_once()
    n = env.meta.get(nid)
    assert n["state"] == "staged" and env.meta.parts_of(nid) == [] and env.meta.inflight_all() == []
    assert sorted(env.tg.deleted) == sorted(env.tg.uploads)          # every part we sent was deleted again
    env.tg.during_upload = None
    drain(env.up)                                                       # uploads again cleanly
    assert get(env.fs, "/big.bin") == data and len(env.meta.parts_of(nid)) == 4


def test_replacing_a_multipart_file_moves_all_old_parts_to_old_versions(env):
    put(env.fs, "/big.bin", big(), piece=1 << 20); drain(env.up)
    nid = env.meta.lookup("/big.bin")["id"]
    old = env.meta.msg_ids_of(nid)
    fh = env.fs.open("/big.bin", os.O_WRONLY)                          # overwritten with a small file
    env.fs.truncate("/big.bin", 0, fh); env.fs.write("/big.bin", b"small now", 0, fh); env.fs.release("/big.bin", fh)
    drain(env.up)
    assert env.meta.parts_of(nid) == [] and env.meta.old_versions_older_than(-1) == sorted(old)
    assert get(env.fs, "/big.bin") == b"small now"


def test_purge_deletes_every_part(env):
    put(env.fs, "/big.bin", big(), piece=1 << 20); drain(env.up)
    nid = env.meta.lookup("/big.bin")["id"]
    ids = env.meta.msg_ids_of(nid)
    env.fs.unlink("/big.bin")
    p = Purger(env.meta, env.tg, env.cache, env.tmp / "req.json", env.tmp / "res.json")
    (env.tmp / "req.json").write_text("{}")
    p.tick()
    assert set(ids) <= set(env.tg.deleted) and env.meta.parts_of(nid) == [] and env.meta.trash_list() == []


def test_cleanup_temp_keeps_inflight_enc_files(env):
    keep, junk = env.tmp / "staging" / "5.aaaa.enc", env.tmp / "staging" / "6.bbbb.enc"
    keep.write_bytes(b"k"); junk.write_bytes(b"j")
    n = env.meta.create(ROOT_ID, "f", False, size=1)
    env.meta.inflight_put(n["id"], 0, b"u" * 16, b"w", str(keep), 1)
    assert env.up.cleanup_temp() == 1 and keep.exists() and not junk.exists()


def test_prefetch_and_sequential_read_across_parts(env):
    data = big(); put(env.fs, "/big.bin", data, piece=1 << 20); drain(env.up)
    fh = env.fs.open("/big.bin", os.O_RDONLY)
    out, off = bytearray(), 0
    while off < len(data):
        piece = env.fs.read("/big.bin", 65536, off, fh)
        out += piece; off += len(piece)
    env.fs.release("/big.bin", fh)
    env.cache.wait_idle()
    assert bytes(out) == data


def test_resume_from_an_older_version_that_left_an_encrypted_copy(env):
    """Rows written before step 4 point at a .enc file; resuming must still work and remove that copy."""
    data = big(); put(env.fs, "/big.bin", data, piece=1 << 20)
    calls = {"n": 0}
    real = env.tg.upload_source
    def flaky(*a, **k):
        calls["n"] += 1
        if calls["n"] == 2:
            raise ConnectionError("x")
        return real(*a, **k)
    env.tg.upload_source = flaky
    env.up.run_once()
    nid = env.meta.lookup("/big.bin")["id"]
    old = env.tmp / "staging" / f"{nid}.olderver.enc"; old.write_bytes(b"old copy")
    with env.meta._lock:
        env.meta._db.execute("UPDATE inflight SET enc_path=? WHERE node_id=?", (str(old), nid))
    env.tg.upload_source = real
    env.up._fail.clear()
    drain(env.up)
    assert not old.exists() and get(env.fs, "/big.bin") == data and env.meta.inflight_all() == []


def test_inflight_of_a_deleted_file_is_cleaned_at_start(env):
    put(env.fs, "/big.bin", big(), piece=1 << 20)
    env.tg.fail_uploads = 0
    calls = {"n": 0}
    real = env.tg.upload_source
    def stop_after_one(*a, **k):
        calls["n"] += 1
        if calls["n"] == 2:
            raise ConnectionError("x")
        return real(*a, **k)
    env.tg.upload_source = stop_after_one
    env.up.run_once()
    nid = env.meta.lookup("/big.bin")["id"]
    sent = [p[0] for p in env.meta.inflight_get(nid)["parts"]]
    env.fs.unlink("/big.bin")
    env.up.drop_dead_inflight()
    assert env.meta.inflight_all() == [] and set(sent) <= set(env.tg.deleted)


def test_the_drive_accepts_files_bigger_than_one_telegram_upload(env):
    """Regression (found with a real 2.5 GB Finder copy): the filesystem itself used to refuse > 2 GB with EFBIG."""
    from mfusepy import FuseOSError
    import errno
    fs = TgDrive(env.meta, env.cache, env.master, env.tmp / "staging", env.tmp / "local", env.tracker)
    fs._check_size(5 * 10**9)                                         # 5 GB: fine now
    with pytest.raises(FuseOSError) as e:
        fs._check_size(3 * (1 << 40))                                 # 3 TiB: still refused
    assert e.value.errno == errno.EFBIG


def test_replaced_multipart_file_is_saved_as_a_version_and_reads_back(env):
    data = big()
    put(env.fs, "/big.bin", data, piece=1 << 20); drain(env.up)
    nid = env.meta.lookup("/big.bin")["id"]
    parts = env.meta.parts_of(nid)
    fh = env.fs.open("/big.bin", os.O_WRONLY)
    env.fs.truncate("/big.bin", 0, fh); env.fs.write("/big.bin", b"small now", 0, fh); env.fs.release("/big.bin", fh)
    drain(env.up)
    (v,) = env.meta.versions_of(nid)
    assert v["size"] == len(data) and [p["msg_id"] for p in v["parts"]] == [p["msg_id"] for p in parts]
    key = crypto.unwrap(env.master, v["key_wrapped"], v["file_uid"])
    assert env.cache.read(v, key, 0, v["size"]) == data

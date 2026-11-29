"""Writing, staging and the upload queue, with a fake Telegram (no mounting)."""
import errno
import os
import time

import pytest

from mfusepy import FuseOSError
from tgdrive import crypto
from tgdrive.cache import ChunkCache
from tgdrive.config import CHUNK_PLAIN
from tgdrive.fs import TgDrive
from tgdrive.meta import Meta, ROOT_ID
from tgdrive.uploader import MAX_TRIES, Uploader, WriteTracker
from tests.fake import FakeTelegram


@pytest.fixture
def env(tmp_path):
    master = crypto.new_key()
    meta, tg, tracker = Meta(tmp_path / "d.db"), FakeTelegram(), WriteTracker()
    (tmp_path / "staging").mkdir(); (tmp_path / "local").mkdir()
    cache = ChunkCache(tmp_path / "cache", tg, 10**9, prefetch=0)
    fs = TgDrive(meta, cache, master, tmp_path / "staging", tmp_path / "local", tracker)
    up = Uploader(meta, tg, master, tracker, tmp_path / "staging", quiet=0.0)

    class E: pass
    e = E(); e.fs, e.meta, e.tg, e.tracker, e.up, e.tmp, e.cache = fs, meta, tg, tracker, up, tmp_path, cache
    return e


def put(fs, path, data: bytes, piece=32768):
    fh = fs.create(path, 0o644)
    for off in range(0, len(data), piece):
        fs.write(path, data[off:off + piece], off, fh)
    fs.release(path, fh)


def get(fs, path) -> bytes:
    fh = fs.open(path, os.O_RDONLY)
    out, off = b"", 0
    while True:
        part = fs.read(path, 100_000, off, fh)
        if not part:
            break
        out, off = out + part, off + len(part)
    fs.release(path, fh)
    return out


def node(e, path): return e.meta.lookup(path)


def test_create_write_read_back_before_upload(env):
    put(env.fs, "/a.txt", b"hello world")
    n = node(env, "/a.txt")
    assert n["state"] == "staged" and n["size"] == 11 and os.path.exists(n["staging"])
    assert env.fs.getattr("/a.txt")["st_size"] == 11 and get(env.fs, "/a.txt") == b"hello world"


def test_upload_commits_and_telegram_only_has_ciphertext(env):
    data = os.urandom(CHUNK_PLAIN + 5000)
    put(env.fs, "/f.bin", data)
    assert env.up.run_once() is True
    n = node(env, "/f.bin")
    assert n["state"] == "uploaded" and n["msg_id"] in env.tg.blobs and n["staging"] is None
    assert not os.path.exists(env.tmp / "staging" / f"{n['id']}.stage")
    assert data[:64] not in env.tg.blobs[n["msg_id"]] and len(env.tg.blobs[n["msg_id"]]) == crypto.enc_size(len(data))
    assert get(env.fs, "/f.bin") == data                             # now read back through cache + decrypt
    assert env.up.run_once() is False                                # nothing left


def test_quiet_rule_open_handle_and_recent_write_block_upload(env):
    env.up.quiet = 0.3
    fh = env.fs.create("/slow.bin", 0o644)
    env.fs.write("/slow.bin", b"x" * 1000, 0, fh)
    time.sleep(0.4)
    assert env.up.run_once() is False                                # still open for writing -> never uploaded
    env.fs.release("/slow.bin", fh)
    assert env.up.run_once() is False                                # closed, but not quiet for 0.3 s yet
    time.sleep(0.35)
    assert env.up.run_once() is True and node(env, "/slow.bin")["state"] == "uploaded"


def test_finder_sequence_create_release_reopen_truncate_write(env):
    fs = env.fs
    fh = fs.create("/m.mp4", 0o644); fs.release("/m.mp4", fh)       # Finder: create then release the EMPTY file
    assert env.up.run_once() in (True, False) and not env.tg.uploads  # empty file must not be uploaded
    fh = fs.open("/m.mp4", os.O_WRONLY); fs.truncate("/m.mp4", 0, fh)
    data = os.urandom(300_000)
    for off in range(0, len(data), 32768):
        fs.write("/m.mp4", data[off:off + 32768], off, fh)
    fs.release("/m.mp4", fh)
    assert env.up.run_once() is True and len(env.tg.uploads) == 1
    assert get(fs, "/m.mp4") == data


def test_empty_file_is_finalised_never_uploaded_then_can_be_written_later(env):
    fh = env.fs.create("/e.txt", 0o644); env.fs.release("/e.txt", fh)
    env.up.run_once()
    n = node(env, "/e.txt")
    assert n["state"] == "uploaded" and n["msg_id"] is None and not env.tg.uploads
    assert get(env.fs, "/e.txt") == b""
    fh = env.fs.open("/e.txt", os.O_RDWR); env.fs.write("/e.txt", b"later", 0, fh); env.fs.release("/e.txt", fh)
    assert node(env, "/e.txt")["state"] == "staged"
    env.up.run_once()
    assert get(env.fs, "/e.txt") == b"later" and len(env.tg.uploads) == 1


def test_edit_uploaded_file_copy_on_write_and_old_version_kept(env):
    data = os.urandom(CHUNK_PLAIN * 2 + 100)
    put(env.fs, "/doc.bin", data); env.up.run_once()
    old_msg = node(env, "/doc.bin")["msg_id"]
    reader = env.fs.open("/doc.bin", os.O_RDONLY)                    # a reader opened BEFORE the edit
    fh = env.fs.open("/doc.bin", os.O_RDWR)
    env.fs.write("/doc.bin", b"EDITED", 10, fh); env.fs.release("/doc.bin", fh)
    edited = data[:10] + b"EDITED" + data[16:]
    assert node(env, "/doc.bin")["state"] == "staged" and get(env.fs, "/doc.bin") == edited
    env.up.run_once()
    n = node(env, "/doc.bin")
    assert n["state"] == "uploaded" and n["msg_id"] != old_msg
    assert env.meta.old_versions_older_than(-1) == [old_msg]         # kept for purge, not deleted automatically
    assert old_msg in env.tg.blobs and old_msg not in env.tg.deleted
    assert get(env.fs, "/doc.bin") == edited
    assert env.fs.read("/doc.bin", 20, 0, reader) == edited[:20]     # old handle follows the new key


def test_truncate_uploaded_file_to_zero_does_not_download(env):
    put(env.fs, "/t.bin", os.urandom(200_000)); env.up.run_once()
    old = node(env, "/t.bin")["msg_id"]; reads = len(env.tg.reads)
    env.fs.truncate("/t.bin", 0)
    assert len(env.tg.reads) == reads                                # no copy-on-write download for truncate(0)
    env.up.run_once()
    n = node(env, "/t.bin")
    assert n["size"] == 0 and n["msg_id"] is None and env.meta.old_versions_older_than(-1) == [old]


def test_write_during_upload_discards_it_and_uploads_the_new_content(env):
    put(env.fs, "/r.bin", b"A" * 100_000)

    def writer_sneaks_in():                                          # an app edits the file while it uploads
        env.tg.during_upload = None
        fh = env.fs.open("/r.bin", os.O_RDWR)
        env.fs.write("/r.bin", b"B" * 10, 0, fh)
        env.fs.release("/r.bin", fh)
    env.tg.during_upload = writer_sneaks_in
    env.up.run_once()
    assert node(env, "/r.bin")["state"] == "staged"                  # NOT committed: generation changed
    assert env.tg.deleted == [env.tg.uploads[0]]                      # the stale upload was removed from Telegram
    assert os.path.exists(node(env, "/r.bin")["staging"])             # the staging file (newest bytes) survived
    env.up.run_once()
    assert node(env, "/r.bin")["state"] == "uploaded"
    assert get(env.fs, "/r.bin") == b"B" * 10 + b"A" * 99_990


def test_open_writer_at_commit_time_also_blocks_the_commit(env):
    put(env.fs, "/h.bin", b"A" * 50_000)
    holder = {}
    def open_handle():                                               # handle opened (no write yet) during the upload
        env.tg.during_upload = None
        holder["fh"] = env.fs.open("/h.bin", os.O_RDWR)
    env.tg.during_upload = open_handle
    env.up.run_once()
    assert node(env, "/h.bin")["state"] == "staged" and env.tg.deleted == [env.tg.uploads[0]]
    env.fs.release("/h.bin", holder["fh"])
    env.up.run_once()
    assert node(env, "/h.bin")["state"] == "uploaded"


def test_failed_upload_is_retried_later_then_given_up(env):
    put(env.fs, "/x.bin", b"data" * 1000)
    nid = node(env, "/x.bin")["id"]
    env.tg.fail_uploads = 99
    env.tg.fail_with = lambda: RuntimeError("telegram said no")              # not internet trouble: given up on
    assert env.up.run_once() is True
    assert node(env, "/x.bin")["state"] == "staged" and os.path.exists(node(env, "/x.bin")["staging"])
    assert env.up.run_once() is False                                # backing off (30 s)
    for _ in range(MAX_TRIES):
        env.up._fail[nid] = (env.up._fail[nid][0], 0)                # skip the wait
        env.up.run_once()
    assert nid in env.up.stuck and node(env, "/x.bin")["state"] == "staged"     # data still safe locally
    env.tg.fail_uploads = 0
    del env.up.stuck[nid]; env.up._fail.pop(nid)
    assert env.up.run_once() is True and node(env, "/x.bin")["state"] == "uploaded"


def test_restart_resumes_an_interrupted_upload(env):
    put(env.fs, "/c.bin", b"crash" * 5000)
    env.meta.update(node(env, "/c.bin")["id"], state="uploading")    # as if the daemon died mid-upload
    fresh = Uploader(env.meta, env.tg, env.fs._master, env.tracker, env.tmp / "staging", quiet=0.0)
    fresh.meta.requeue_uploading()
    assert fresh.run_once() is True and get(env.fs, "/c.bin") == b"crash" * 5000


def test_finder_junk_stays_local_and_is_never_uploaded(env):
    for name in (".DS_Store", "._photo.jpg"):
        put(env.fs, "/" + name, b"junk" * 100)
        n = node(env, "/" + name)
        assert n["state"] == "local" and n["staging"].startswith(str(env.tmp / "local"))
        assert get(env.fs, "/" + name) == b"junk" * 100
    assert env.up.run_once() is False and not env.tg.uploads
    path = node(env, "/._photo.jpg")["staging"]
    env.fs.unlink("/._photo.jpg")
    assert node(env, "/._photo.jpg") is None and not os.path.exists(path)        # really gone, not in the trash
    assert env.meta.trash_list() == []


def test_folders_rename_delete_and_restore(env):
    fs = env.fs
    fs.mkdir("/Videos", 0o755)
    put(fs, "/Videos/a.bin", os.urandom(50_000)); env.up.run_once()
    with pytest.raises(FuseOSError) as e: fs.rmdir("/Videos")
    assert e.value.errno == errno.ENOTEMPTY
    with pytest.raises(FuseOSError) as e: fs.mkdir("/Videos", 0o755)
    assert e.value.errno == errno.EEXIST
    fs.rename("/Videos", "/Movies")
    assert node(env, "/Movies/a.bin") and node(env, "/Videos") is None
    data = get(fs, "/Movies/a.bin")
    fs.unlink("/Movies/a.bin")
    assert node(env, "/Movies/a.bin") is None and [t["name"] for t in env.meta.trash_list()] == ["a.bin"]
    env.meta.restore(env.meta.trash_list()[0]["id"])
    assert get(fs, "/Movies/a.bin") == data
    fs.unlink("/Movies/a.bin"); fs.rmdir("/Movies")
    assert node(env, "/Movies") is None


def test_rename_over_existing_and_error_codes(env):
    fs = env.fs
    put(fs, "/a", b"1"); put(fs, "/b", b"2")
    fs.rename("/a", "/b")
    assert get(fs, "/b") == b"1" and len(env.meta.trash_list()) == 1
    for call, err in [(lambda: fs.create("/b", 0o644), errno.EEXIST), (lambda: fs.create("/no/dir/f", 0o644), errno.ENOENT),
                      (lambda: fs.unlink("/"), errno.EISDIR), (lambda: fs.rmdir("/b"), errno.ENOTDIR),
                      (lambda: fs.rename("/nope", "/x"), errno.ENOENT), (lambda: fs.open("/", os.O_RDONLY), errno.EISDIR)]:
        with pytest.raises(FuseOSError) as e: call()
        assert e.value.errno == err


def test_trashed_unuploaded_file_is_not_uploaded_but_keeps_its_bytes(env):
    put(env.fs, "/gone.bin", b"precious" * 100)
    staging = node(env, "/gone.bin")["staging"]
    env.fs.unlink("/gone.bin")
    assert env.up.run_once() is False and not env.tg.uploads and os.path.exists(staging)
    env.meta.restore(env.meta.trash_list()[0]["id"])
    assert env.up.run_once() is True and get(env.fs, "/gone.bin") == b"precious" * 100


def test_too_big_files_are_refused_with_efbig_and_leave_nothing_behind(env):
    env.fs.size_limit = crypto.enc_size(100_000)
    fh = env.fs.create("/big", 0o644)
    env.fs.write("/big", b"x" * 90_000, 0, fh)
    with pytest.raises(FuseOSError) as e: env.fs.write("/big", b"y" * 20_000, 90_000, fh)
    assert e.value.errno == errno.EFBIG and node(env, "/big")["size"] == 90_000
    with pytest.raises(FuseOSError) as e: env.fs.truncate("/big", 10**9, fh)
    assert e.value.errno == errno.EFBIG
    env.fs.release("/big", fh)
    env.up.run_once()
    assert len(get(env.fs, "/big")) == 90_000 and len(env.tg.uploads) == 1       # only the valid part was ever uploaded


def test_open_with_trunc_and_utimens(env):
    put(env.fs, "/w.txt", b"long old content")
    fh = env.fs.open("/w.txt", os.O_WRONLY | os.O_TRUNC)
    env.fs.write("/w.txt", b"new", 0, fh); env.fs.release("/w.txt", fh)
    assert get(env.fs, "/w.txt") == b"new"
    env.fs.utimens("/w.txt", (1_000_000_000.0, 1_000_000_000.0))
    assert env.fs.getattr("/w.txt")["st_mtime"] == 1_000_000_000.0


def test_large_multichunk_file_written_in_small_pieces_round_trips(env):
    data = os.urandom(3 * CHUNK_PLAIN + 123_457)
    put(env.fs, "/big.mp4", data)
    assert env.up.run_once() is True
    env.cache.drop(node(env, "/big.mp4")["msg_id"])
    assert get(env.fs, "/big.mp4") == data


def test_startup_removes_leftover_encrypted_temp_files_but_keeps_staging(env):
    put(env.fs, "/k.bin", b"keep me" * 1000)
    leftover = env.tmp / "staging" / "7.deadbeef.enc"
    leftover.write_bytes(b"x" * 100)
    assert env.up.cleanup_temp() == 1 and not leftover.exists()
    assert os.path.exists(node(env, "/k.bin")["staging"])            # the real (plaintext) staging file is untouched


def test_deleting_an_empty_unuploaded_file_leaves_no_staging_file(env):
    fh = env.fs.create("/zero", 0o644); env.fs.release("/zero", fh)
    staging = node(env, "/zero")["staging"]
    assert os.path.exists(staging)
    env.fs.unlink("/zero")
    assert not os.path.exists(staging) and node(env, "/zero") is None
    env.meta.restore(env.meta.trash_list()[0]["id"])                 # restoring an empty file still works
    assert get(env.fs, "/zero") == b"" and node(env, "/zero")["state"] == "uploaded"

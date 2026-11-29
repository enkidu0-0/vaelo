"""fs.py without mounting: call the FUSE methods directly with a fake Telegram."""
import errno
import os
import stat

import pytest

from mfusepy import FuseOSError
from tgdrive import crypto
from tgdrive.cache import ChunkCache
from tgdrive.config import CHUNK_ENC, CHUNK_PLAIN
from tgdrive.fs import ENOATTR, TgDrive, VIRTUAL_NOINDEX
from tgdrive.meta import Meta, ROOT_ID
from tests.test_cache import FakeBridge


@pytest.fixture
def env(tmp_path):
    master = crypto.new_key()
    meta = Meta(tmp_path / "d.db")
    fb = FakeBridge()
    cache = ChunkCache(tmp_path / "cache", fb, 10**9, prefetch=0)
    fs = TgDrive(meta, cache, master, tmp_path / "staging")

    def add_file(parent, name, data: bytes, msg_id):
        key, uid = crypto.new_key(), crypto.new_uid()
        (tmp_path / "p").write_bytes(data)
        crypto.encrypt_file(tmp_path / "p", tmp_path / "e", key, uid)
        fb.add(msg_id, (tmp_path / "e").read_bytes())
        return meta.create(parent, name, False, size=len(data), msg_id=msg_id, file_uid=uid,
                           key_wrapped=crypto.wrap(master, key, uid))
    return fs, meta, add_file, tmp_path


def read_all(fs, path, chunk=100_000):
    fh = fs.open(path, os.O_RDONLY)
    out, off = b"", 0
    while True:
        part = fs.read(path, chunk, off, fh)
        if not part:
            break
        out, off = out + part, off + len(part)
    fs.release(path, fh)
    return out


def test_root_and_listing(env):
    fs, meta, add, _ = env
    d = meta.create(ROOT_ID, "Movies", True)
    add(d["id"], "a.bin", b"x" * 10, 1)
    a = fs.getattr("/")
    assert stat.S_ISDIR(a["st_mode"]) and a["st_nlink"] == 2 and a["st_uid"] == os.getuid()
    assert sorted(fs.readdir("/", 0)) == sorted([".", "..", "Movies", ".metadata_never_index"])
    assert fs.readdir("/Movies", 0) == [".", "..", "a.bin"]
    assert fs.getattr("/Movies/a.bin")["st_size"] == 10


def test_errors(env):
    fs, meta, add, _ = env
    add(ROOT_ID, "f", b"abc", 1)
    for call in (lambda: fs.getattr("/nope"), lambda: fs.readdir("/nope", 0), lambda: fs.open("/nope", os.O_RDONLY)):
        with pytest.raises(FuseOSError) as e:
            call()
        assert e.value.errno == errno.ENOENT
    with pytest.raises(FuseOSError) as e:
        fs.readdir("/f", 0)
    assert e.value.errno == errno.ENOTDIR
    with pytest.raises(FuseOSError) as e:
        fs.open("/", os.O_RDONLY)
    assert e.value.errno == errno.EISDIR
    with pytest.raises(FuseOSError) as e:
        fs.open(VIRTUAL_NOINDEX, os.O_WRONLY)                       # the virtual file is read-only
    assert e.value.errno == errno.EACCES
    with pytest.raises(FuseOSError) as e:
        fs.getxattr("/f", "com.apple.quarantine")
    assert e.value.errno == ENOATTR and fs.listxattr("/f") == []


def test_read_whole_file_and_ranges(env):
    fs, meta, add, _ = env
    data = os.urandom(2 * CHUNK_PLAIN + 777)
    add(ROOT_ID, "big.bin", data, 5)
    assert read_all(fs, "/big.bin") == data
    fh = fs.open("/big.bin", os.O_RDONLY)
    assert fs.read("/big.bin", 50, CHUNK_PLAIN - 20, fh) == data[CHUNK_PLAIN - 20:CHUNK_PLAIN + 30]
    assert fs.read("/big.bin", 10, len(data) + 5, fh) == b""
    fs.release("/big.bin", fh)
    with pytest.raises(FuseOSError) as e:
        fs.read("/big.bin", 10, 0, fh)                              # released handle
    assert e.value.errno == errno.EBADF


def test_special_names_read_back(env):
    fs, meta, add, _ = env
    for i, name in enumerate(["with space.txt", "emoji 🎬.mp4", "<b>bold"]):
        add(ROOT_ID, name, name.encode() * 3, 10 + i)
        assert read_all(fs, "/" + name) == name.encode() * 3


def test_zero_byte_file(env):
    fs, meta, add, _ = env
    meta.create(ROOT_ID, "empty", False, size=0)
    assert fs.getattr("/empty")["st_size"] == 0 and read_all(fs, "/empty") == b""


def test_staged_file_is_served_from_staging(env):
    fs, meta, add, tmp = env
    stage = tmp / "stage.bin"; stage.write_bytes(b"hello staged world")
    meta.create(ROOT_ID, "new.txt", False, size=18, state="staged", staging=str(stage))
    assert read_all(fs, "/new.txt") == b"hello staged world"


def test_virtual_noindex_file(env):
    fs, *_ = env
    assert fs.getattr(VIRTUAL_NOINDEX)["st_size"] == 0 and fs.access(VIRTUAL_NOINDEX, 0) == 0
    assert read_all(fs, VIRTUAL_NOINDEX) == b""


def test_trashed_file_disappears_and_open_handle_gets_enoent(env):
    fs, meta, add, _ = env
    f = add(ROOT_ID, "gone", b"data", 3)
    fh = fs.open("/gone", os.O_RDONLY)
    meta.trash(f["id"])
    with pytest.raises(FuseOSError):
        fs.getattr("/gone")
    with pytest.raises(FuseOSError) as e:
        fs.read("/gone", 4, 0, fh)
    assert e.value.errno == errno.ENOENT


def test_corruption_and_wrong_master_key_give_eio_not_garbage(env):
    fs, meta, add, tmp_path = env
    add(ROOT_ID, "f", os.urandom(1000), 7)
    blob = bytearray(fs.cache.bridge.blobs[7]); blob[100] ^= 1
    fs.cache.bridge.blobs[7] = bytes(blob)
    fh = fs.open("/f", os.O_RDONLY)
    with pytest.raises(FuseOSError) as e:
        fs.read("/f", 10, 0, fh)
    assert e.value.errno == errno.EIO
    wrong = TgDrive(meta, fs.cache, crypto.new_key(), tmp_path / 'staging')             # key unwrap fails -> EIO at open
    with pytest.raises(FuseOSError) as e:
        wrong.open("/f", os.O_RDONLY)
    assert e.value.errno == errno.EIO


def test_auth_lost_triggers_callback(env):
    from tgdrive.bridge import AuthLost
    fs, meta, add, _ = env
    add(ROOT_ID, "f", b"abc", 2)
    called = []
    fs._on_auth_lost = lambda: called.append(1)
    fs.cache.bridge.read_enc_chunk = lambda *a: (_ for _ in ()).throw(AuthLost("x"))
    fh = fs.open("/f", os.O_RDONLY)
    with pytest.raises(FuseOSError) as e:
        fs.read("/f", 3, 0, fh)
    assert e.value.errno == errno.EIO and called == [1]

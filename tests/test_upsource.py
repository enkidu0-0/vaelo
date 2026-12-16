"""Encrypt-while-uploading produces exactly the stored format."""
import sys
import os

import pytest

from tgdrive import crypto
from tgdrive.config import CHUNK_ENC, CHUNK_PLAIN
from tgdrive.upsource import EncryptingSource, FileChanged


@pytest.mark.parametrize("size", [1, 1000, CHUNK_PLAIN - 1, CHUNK_PLAIN, CHUNK_PLAIN + 1, 3 * CHUNK_PLAIN, 3 * CHUNK_PLAIN + 7])
def test_same_format_as_encrypt_file(tmp_path, size):
    plain = os.urandom(size); src = tmp_path / "p"; src.write_bytes(plain)
    key, uid = crypto.new_key(), crypto.new_uid()
    s = EncryptingSource(src, key, uid, size)
    enc = s.read_all()
    assert len(enc) == s.size == crypto.enc_size(size)
    assert all(len(s2) == CHUNK_ENC for s2 in [enc[i:i + CHUNK_ENC] for i in range(0, len(enc) - CHUNK_ENC, CHUNK_ENC)])
    e = tmp_path / "e"; e.write_bytes(enc); out = tmp_path / "o"
    assert crypto.decrypt_file(e, out, key, uid) == size and out.read_bytes() == plain


def test_ranges_join_into_the_whole_file(tmp_path):
    size = 7 * CHUNK_PLAIN + 123
    plain = os.urandom(size); src = tmp_path / "p"; src.write_bytes(plain)
    key, uid = crypto.new_key(), crypto.new_uid()
    pieces = [EncryptingSource(src, key, uid, size, f, min(3, 8 - f)).read_all() for f in range(0, 8, 3)]
    e = tmp_path / "e"; e.write_bytes(b"".join(pieces)); out = tmp_path / "o"
    crypto.decrypt_file(e, out, key, uid)
    assert out.read_bytes() == plain


def test_changed_files_are_noticed(tmp_path):
    src = tmp_path / "p"; src.write_bytes(b"x" * (2 * CHUNK_PLAIN))
    key, uid = crypto.new_key(), crypto.new_uid()
    with pytest.raises(FileChanged):
        with EncryptingSource(src, key, uid, 2 * CHUNK_PLAIN + 5):       # size differs from the start
            pass
    s = EncryptingSource(src, key, uid, 2 * CHUNK_PLAIN)
    with s:
        s.part(0)
        with open(src, "r+b") as f:
            f.truncate(CHUNK_PLAIN + 10)                                 # shrunk in place while uploading
        with pytest.raises(FileChanged):
            s.part(1)


@pytest.mark.skipif(sys.platform == "win32", reason="Windows will not replace a file that is open; only the Mac drive (fpserver) does that")
def test_a_replaced_file_keeps_being_read_as_it_was(tmp_path):
    src = tmp_path / "p"; old = os.urandom(2 * CHUNK_PLAIN); src.write_bytes(old)
    key, uid = crypto.new_key(), crypto.new_uid()
    s = EncryptingSource(src, key, uid, len(old))
    with s:
        a = s.part(0)
        new = tmp_path / "n"; new.write_bytes(os.urandom(len(old))); os.replace(new, src)   # the native drive's put_commit
        b = s.part(1)
    e = tmp_path / "e"; e.write_bytes(a + b); out = tmp_path / "o"
    crypto.decrypt_file(e, out, key, uid)
    assert out.read_bytes() == old

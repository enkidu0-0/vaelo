import os
import random

import pytest

from tgdrive import crypto
from tgdrive.config import CHUNK_ENC, CHUNK_PLAIN, OVERHEAD
from tgdrive.crypto import InvalidTag

KEY, UID = crypto.new_key(), crypto.new_uid()


def enc_bytes(data: bytes, tmp_path, key=KEY, uid=UID) -> bytes:
    src, dst = tmp_path / "p.bin", tmp_path / "e.bin"
    src.write_bytes(data)
    assert crypto.encrypt_file(src, dst, key, uid) == len(data)
    return dst.read_bytes()


def dec_bytes(blob: bytes, tmp_path, key=KEY, uid=UID) -> bytes:
    src, dst = tmp_path / "x.enc", tmp_path / "x.plain"
    src.write_bytes(blob)
    crypto.decrypt_file(src, dst, key, uid)
    return dst.read_bytes()


def test_constants():
    assert CHUNK_ENC == 524288 and CHUNK_PLAIN == 524260 and OVERHEAD == 28


def test_recovery_key_roundtrip_and_format():
    m = crypto.new_key()
    r = crypto.to_recovery(m)
    assert r.count("-") == 12 and len(r.replace("-", "")) == 52
    assert crypto.from_recovery(r) == m
    assert crypto.from_recovery(r.lower().replace("-", " ")) == m       # typed in lower case with spaces


@pytest.mark.parametrize("bad", ["", "ABCD", "not a key!!", "A" * 52, crypto.to_recovery(os.urandom(32))[:-5]])
def test_wrong_recovery_key_rejected_or_differs(bad):
    m = crypto.new_key()
    try:
        assert crypto.from_recovery(bad) != m
    except ValueError:
        pass


def test_wrap_unwrap():
    master, fk, uid = crypto.new_key(), crypto.new_key(), crypto.new_uid()
    blob = crypto.wrap(master, fk, uid)
    assert crypto.unwrap(master, blob, uid) == fk
    with pytest.raises(InvalidTag):
        crypto.unwrap(master, blob, crypto.new_uid())                  # bound to the file uid
    with pytest.raises(InvalidTag):
        crypto.unwrap(crypto.new_key(), blob, uid)                     # wrong master key


@pytest.mark.parametrize("size", [0, 1, 100, CHUNK_PLAIN - 1, CHUNK_PLAIN, CHUNK_PLAIN + 1,
                                  2 * CHUNK_PLAIN, 3 * CHUNK_PLAIN + 17, 3_000_000])
def test_file_roundtrip_and_sizes(tmp_path, size):
    data = os.urandom(size)
    blob = enc_bytes(data, tmp_path)
    assert len(blob) == crypto.enc_size(size)
    assert crypto.chunk_count(size) == max(1, -(-size // CHUNK_PLAIN))
    # all chunks except the last are exactly CHUNK_ENC long
    assert all(len(blob[i:i + CHUNK_ENC]) == CHUNK_ENC for i in range(0, len(blob) - CHUNK_ENC, CHUNK_ENC))
    assert dec_bytes(blob, tmp_path) == data


def test_chunkwise_decrypt_matches_random_offsets(tmp_path):
    data = os.urandom(3 * CHUNK_PLAIN + 12345)
    blob = enc_bytes(data, tmp_path)
    n = crypto.chunk_count(len(data))
    rnd = random.Random(1)
    for _ in range(200):
        p = rnd.randrange(len(data))
        idx, inner = crypto.locate(p)
        s, e = crypto.enc_range(idx)
        plain = crypto.decrypt_chunk(KEY, UID, idx, blob[s:e], last=(idx == n - 1))
        assert plain[inner] == data[p]
        assert idx * CHUNK_PLAIN + inner == p


def test_flipped_byte_detected(tmp_path):
    blob = bytearray(enc_bytes(os.urandom(2 * CHUNK_PLAIN + 5), tmp_path))
    for pos in (0, 20, CHUNK_ENC + 100, len(blob) - 1):               # nonce, body, 2nd chunk, tag
        bad = bytearray(blob); bad[pos] ^= 1
        with pytest.raises(InvalidTag):
            dec_bytes(bytes(bad), tmp_path)


def test_swapped_chunks_detected(tmp_path):
    blob = enc_bytes(os.urandom(3 * CHUNK_PLAIN + 5), tmp_path)
    c = [blob[i:i + CHUNK_ENC] for i in range(0, len(blob), CHUNK_ENC)]
    c[0], c[1] = c[1], c[0]
    with pytest.raises(InvalidTag):
        dec_bytes(b"".join(c), tmp_path)


def test_dropping_last_chunk_detected(tmp_path):
    blob = enc_bytes(os.urandom(3 * CHUNK_PLAIN + 5), tmp_path)
    with pytest.raises(InvalidTag):
        dec_bytes(blob[:3 * CHUNK_ENC], tmp_path)                      # new "last" chunk was encrypted with last=False
    with pytest.raises(InvalidTag):
        dec_bytes(b"", tmp_path)                                       # empty input is never valid


def test_chunk_from_another_file_or_key_rejected(tmp_path):
    data = os.urandom(CHUNK_PLAIN + 10)
    blob = enc_bytes(data, tmp_path)
    with pytest.raises(InvalidTag):
        dec_bytes(blob, tmp_path, uid=crypto.new_uid())
    with pytest.raises(InvalidTag):
        dec_bytes(blob, tmp_path, key=crypto.new_key())


def test_same_data_encrypts_differently_each_time(tmp_path):
    d = os.urandom(1000)
    assert enc_bytes(d, tmp_path) != enc_bytes(d, tmp_path)           # random nonces

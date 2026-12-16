import os
import random
import threading
import time

import pytest

from tgdrive import crypto
from tgdrive.cache import ChunkCache
from tgdrive.config import CHUNK_ENC, CHUNK_PLAIN


class FakeBridge:
    """Serves chunks of an encrypted blob from memory and counts calls."""
    def __init__(self, delay=0.0):
        self.blobs, self.calls, self.delay = {}, [], delay
        self._mu = threading.Lock()

    def add(self, msg_id, blob): self.blobs[msg_id] = blob

    def read_enc_chunk(self, msg_id, idx):
        with self._mu: self.calls.append((msg_id, idx))
        if self.delay: time.sleep(self.delay)
        return self.blobs[msg_id][idx * CHUNK_ENC:(idx + 1) * CHUNK_ENC]


def make_file(tmp_path, size, msg_id=1):
    key, uid = crypto.new_key(), crypto.new_uid()
    data = os.urandom(size)
    (tmp_path / "p").write_bytes(data)
    crypto.encrypt_file(tmp_path / "p", tmp_path / "e", key, uid)
    node = dict(msg_id=msg_id, file_uid=uid, size=size)
    return node, key, data, (tmp_path / "e").read_bytes()


@pytest.fixture
def setup(tmp_path):
    def build(size=3 * CHUNK_PLAIN + 12345, max_bytes=10**9, prefetch=0, delay=0.0):
        node, key, data, blob = make_file(tmp_path, size)
        fb = FakeBridge(delay); fb.add(1, blob)
        c = ChunkCache(tmp_path / "cache", fb, max_bytes, prefetch=prefetch)
        return c, fb, node, key, data
    return build


def test_random_reads_match_plaintext(setup):
    c, fb, node, key, data = setup()
    rnd = random.Random(7)
    for _ in range(150):
        off = rnd.randrange(len(data)); ln = rnd.choice([1, 100, CHUNK_PLAIN - 1, CHUNK_PLAIN, 3 * CHUNK_PLAIN, 10**7])
        assert c.read(node, key, off, ln) == data[off:off + ln]


def test_borders_and_last_partial_chunk(setup):
    c, fb, node, key, data = setup()
    for off, ln in [(0, 1), (CHUNK_PLAIN - 1, 2), (CHUNK_PLAIN, 1), (2 * CHUNK_PLAIN - 5, 10),
                    (len(data) - 1, 1), (len(data) - 5, 100), (0, len(data))]:
        assert c.read(node, key, off, ln) == data[off:off + ln]


def test_past_end_and_zero_length_and_empty_file(setup, tmp_path):
    c, fb, node, key, data = setup()
    assert c.read(node, key, len(data), 10) == b"" and c.read(node, key, len(data) + 99, 10) == b""
    assert c.read(node, key, 5, 0) == b"" and c.read(node, key, -1, 10) == b""
    empty = dict(msg_id=9, file_uid=crypto.new_uid(), size=0)
    n0 = len(fb.calls)
    assert c.read(empty, crypto.new_key(), 0, 100) == b"" and len(fb.calls) == n0     # no Telegram call


def test_second_read_comes_from_disk(setup):
    c, fb, node, key, data = setup()
    c.read(node, key, 0, len(data))
    n = len(fb.calls)
    assert c.read(node, key, 1000, 50000) == data[1000:51000] and len(fb.calls) == n


def test_cache_holds_only_encrypted_bytes(setup):
    c, fb, node, key, data = setup()
    c.read(node, key, 0, len(data))
    for f in c.root.rglob("*"):
        if f.is_file():
            assert data[:64] not in f.read_bytes() and data[1000:1064] not in f.read_bytes()


def test_eviction_keeps_size_under_limit_and_data_still_correct(setup):
    c, fb, node, key, data = setup(size=8 * CHUNK_PLAIN, max_bytes=3 * CHUNK_ENC)
    for i in range(8):
        assert c.read(node, key, i * CHUNK_PLAIN, 100) == data[i * CHUNK_PLAIN:i * CHUNK_PLAIN + 100]
    c.evict()
    on_disk = sum(f.stat().st_size for f in c.root.rglob("*") if f.is_file())
    assert on_disk <= 3 * CHUNK_ENC and c.size() == on_disk
    assert c.read(node, key, 0, 100) == data[:100]                 # evicted chunk is fetched again


def test_same_chunk_never_fetched_twice_at_once(setup):
    c, fb, node, key, data = setup(delay=0.3)
    out = []
    ts = [threading.Thread(target=lambda: out.append(c.read(node, key, 10, 100))) for _ in range(8)]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert all(o == data[10:110] for o in out)
    assert fb.calls.count((1, 0)) == 1


def test_sequential_reads_prefetch_next_chunks(setup):
    c, fb, node, key, data = setup(size=10 * CHUNK_PLAIN, prefetch=4)
    c.read(node, key, 0, 1000)
    c.wait_idle()
    assert {idx for _, idx in fb.calls} == {0, 1, 2, 3, 4}          # chunk 0 + 4 prefetched
    n = len(fb.calls)
    assert c.read(node, key, 1000, CHUNK_PLAIN) == data[1000:1000 + CHUNK_PLAIN]   # sequential continue
    c.wait_idle()
    assert len(fb.calls) > n and (1, 1) in fb.calls


def test_random_access_does_not_prefetch(setup):
    c, fb, node, key, data = setup(size=10 * CHUNK_PLAIN, prefetch=4)
    c.read(node, key, 5 * CHUNK_PLAIN + 7, 100)
    c.wait_idle()
    assert {idx for _, idx in fb.calls} == {5}


def test_prefetch_failure_does_not_break_reads(setup):
    c, fb, node, key, data = setup(size=6 * CHUNK_PLAIN, prefetch=3)
    orig = fb.read_enc_chunk
    fb.read_enc_chunk = lambda m, i: (_ for _ in ()).throw(TimeoutError()) if i > 0 else orig(m, i)
    assert c.read(node, key, 0, 1000) == data[:1000]
    c.wait_idle()
    fb.read_enc_chunk = orig
    assert c.read(node, key, CHUNK_PLAIN, 100) == data[CHUNK_PLAIN:CHUNK_PLAIN + 100]


def test_tampered_chunk_is_refused_and_not_kept(setup):
    c, fb, node, key, data = setup()
    good = fb.blobs[1]
    bad = bytearray(good); bad[CHUNK_ENC + 50] ^= 1
    fb.blobs[1] = bytes(bad)
    with pytest.raises(crypto.InvalidTag):
        c.read(node, key, CHUNK_PLAIN + 10, 20)
    assert c.get(1, 1) is None                                      # bad chunk dropped from the cache
    fb.blobs[1] = good                                              # "re-download" now returns the good one
    assert c.read(node, key, CHUNK_PLAIN + 10, 20) == data[CHUNK_PLAIN + 10:CHUNK_PLAIN + 30]


def test_truncated_chunk_refused(setup):
    c, fb, node, key, data = setup()
    fb.blobs[1] = fb.blobs[1][:CHUNK_ENC - 10] + fb.blobs[1][CHUNK_ENC:]    # chunk 0 loses 10 bytes
    with pytest.raises(crypto.InvalidTag):
        c.read(node, key, 0, 10)


def test_wrong_key_refused(setup):
    c, fb, node, key, data = setup()
    with pytest.raises(crypto.InvalidTag):
        c.read(node, crypto.new_key(), 0, 10)


def test_drop(setup):
    c, fb, node, key, data = setup()
    c.read(node, key, 0, len(data))
    assert c.size() > 0
    c.drop(1)
    assert c.size() == 0 and not (c.root / "1").exists()


def test_size_counter_survives_restart(setup, tmp_path):
    c, fb, node, key, data = setup()
    c.read(node, key, 0, len(data))
    again = ChunkCache(tmp_path / "cache", fb, 10**9)
    assert again.size() == c.size()


def test_a_multi_chunk_read_fetches_its_missing_chunks_in_parallel(tmp_path):
    """A cold 6-chunk read used to cost 6 round trips one after another; now they overlap (Telegram latency dominates)."""
    import os, threading, time
    from tgdrive import crypto
    from tgdrive.config import CHUNK_PLAIN
    from tests.fake import FakeTelegram
    tg = FakeTelegram(); master = crypto.new_key(); key, uid = crypto.new_key(), crypto.new_uid()
    data = os.urandom(6 * CHUNK_PLAIN + 100)
    src, enc = tmp_path / "s", tmp_path / "e"; src.write_bytes(data); crypto.encrypt_file(src, enc, key, uid)
    tg.add(7, enc.read_bytes())
    node = {"id": 1, "msg_id": 7, "file_uid": uid, "size": len(data)}
    live = peak = 0; mu = threading.Lock(); real = tg.read_enc_chunk
    def slow(msg, idx):
        nonlocal live, peak
        with mu: live += 1; peak = max(peak, live)
        time.sleep(0.15)
        with mu: live -= 1
        return real(msg, idx)
    tg.read_enc_chunk = slow
    cache = ChunkCache(tmp_path / "c", tg, 10**9, prefetch=0)
    t0 = time.time()
    assert cache.read(node, key, 0, len(data)) == data
    limit = 0.15 * 6 * (1.0 if os.name == "nt" else 0.7)           # (Windows runners have coarse timers and slow first writes)
    assert peak >= 4 and time.time() - t0 < limit                    # faster than 6 x 150 ms in a row
    tg.read_enc_chunk = lambda *a: (_ for _ in ()).throw(AssertionError("fetched again"))
    assert cache.read(node, key, 5000, 100000) == data[5000:105000]          # now all from disk

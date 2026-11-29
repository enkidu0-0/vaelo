"""Several small files upload at the same time; a big file uploads alone; nothing uploads twice."""
import threading
import time

import pytest

from tgdrive import config, crypto
from tgdrive.cache import ChunkCache
from tgdrive.fs import TgDrive
from tgdrive.meta import Meta
from tgdrive.uploader import Uploader, WriteTracker
from tests.fake import FakeTelegram
from tests.test_fs_write import get, put


@pytest.fixture
def env(tmp_path):
    master = crypto.new_key()
    meta, tg, tracker = Meta(tmp_path / "d.db"), FakeTelegram(), WriteTracker()
    (tmp_path / "staging").mkdir(); (tmp_path / "local").mkdir()
    cache = ChunkCache(tmp_path / "cache", tg, 10**9, prefetch=0, parts_lookup=meta.parts_of)
    fs = TgDrive(meta, cache, master, tmp_path / "staging", tmp_path / "local", tracker)
    up = Uploader(meta, tg, master, tracker, tmp_path / "staging", quiet=0.0)

    class E: pass
    e = E(); e.fs, e.meta, e.tg, e.tracker, e.up, e.tmp = fs, meta, tg, tracker, up, tmp_path
    # instrument the fake: how many uploads overlap right now, and the most that ever did
    e.now = e.peak = 0
    e.mu = threading.Lock()
    e.gate = None                                           # optional Event: uploads wait here until it is set
    real = tg.upload_source

    def instrumented(src, name, cb=None, connections=None):
        with e.mu:
            e.now += 1; e.peak = max(e.peak, e.now)
        try:
            if e.gate is not None:
                assert e.gate.wait(10), "gate never opened"
            else:
                time.sleep(0.05)
            return real(src, name, cb, connections)
        finally:
            with e.mu:
                e.now -= 1
    tg.upload_source = instrumented
    return e


def finish(env, timeout=10):
    """Run the daemon's dispatch loop until nothing is queued."""
    end = time.time() + timeout
    while time.time() < end:
        env.up.dispatch()
        with env.up._mu:
            busy = bool(env.up._active)
        if not busy and not env.up.queued():
            return
        time.sleep(0.01)
    raise AssertionError("uploads did not finish")


def test_several_small_files_really_upload_at_the_same_time(env):
    for i in range(6):
        put(env.fs, f"/f{i}.txt", b"x" * (1000 + i))
    env.gate = threading.Event()
    assert env.up.dispatch() == config.UPLOAD_PARALLEL_FILES == 4          # as many as allowed, in one go
    end = time.time() + 5
    while env.now < 4 and time.time() < end:
        time.sleep(0.01)
    assert env.now == 4                                                    # four uploads are inside Telegram at once
    env.up.dispatch()
    assert env.now == 4                                                    # the limit holds while they are busy
    env.gate.set()
    env.gate = None
    finish(env)
    assert env.peak == 4
    assert all(env.meta.lookup(f"/f{i}.txt")["state"] == "uploaded" for i in range(6))


def test_nothing_uploads_twice_and_every_file_comes_back_right(env):
    data = {f"/n{i}.bin": bytes([i]) * (5000 + i * 37) for i in range(15)}
    for path, d in data.items():
        put(env.fs, path, d)
    finish(env)
    assert len(env.tg.uploads) == 15 and len(set(env.tg.uploads)) == 15      # exactly one message per file
    assert env.peak <= 4
    for path, d in data.items():
        assert get(env.fs, path) == d
    assert not [f for f in (env.tmp / "staging").iterdir()]                  # staging and temp files all cleaned


def test_small_files_upload_next_to_a_big_one(env, monkeypatch):
    monkeypatch.setattr(config, "SMALL_FILE_ENC_MAX", 50_000)
    put(env.fs, "/a_big.bin", b"B" * 120_000)                              # "big" with the shrunk limit, queued FIRST
    for i in range(4):
        put(env.fs, f"/s{i}.txt", b"s" * 2000)
    env.gate = threading.Event()
    assert env.up.dispatch() == 1 + config.SMALL_BESIDE_BIG                # the big one AND small ones start together
    time.sleep(0.2)
    assert env.now == 1 + config.SMALL_BESIDE_BIG
    assert env.up.dispatch() == 0                                          # small ones beside a big one are capped
    env.gate.set(); env.gate = None
    finish(env)
    assert all(env.meta.lookup(f"/s{i}.txt")["state"] == "uploaded" for i in range(4))
    assert get(env.fs, "/a_big.bin") == b"B" * 120_000


def test_only_one_big_file_at_a_time_and_small_ones_pass_a_waiting_big_one(env, monkeypatch):
    monkeypatch.setattr(config, "SMALL_FILE_ENC_MAX", 50_000)
    put(env.fs, "/a_big.bin", b"A" * 120_000)
    put(env.fs, "/b_big.bin", b"B" * 120_000)
    put(env.fs, "/c_small.txt", b"c" * 2000)
    env.gate = threading.Event()
    assert env.up.dispatch() == 2                                          # a_big + c_small; b_big waits
    with env.up._mu:
        assert sum(env.up._active.values()) == 1
    env.gate.set(); env.gate = None
    seen_two_big = False
    end = time.time() + 10
    while time.time() < end:
        env.up.dispatch()
        with env.up._mu:
            seen_two_big |= sum(env.up._active.values()) > 1
            active = dict(env.up._active)
        if not active and not env.up.queued():
            break
        time.sleep(0.005)
    assert not seen_two_big
    assert get(env.fs, "/a_big.bin") == b"A" * 120_000 and get(env.fs, "/b_big.bin") == b"B" * 120_000


def test_parallel_small_uploads_share_the_connections_but_a_lone_upload_gets_them_all(env):
    put(env.fs, "/one.txt", b"1" * 100)
    finish(env)
    assert env.tg.connections_used[-1] is None                             # alone: the bridge's full default
    for i in range(4):
        put(env.fs, f"/p{i}.txt", b"p" * 100)
    env.gate = threading.Event()
    env.up.dispatch()
    time.sleep(0.2)
    env.gate.set(); env.gate = None
    finish(env)
    used = env.tg.connections_used[1:]
    assert used.count(None) == 1 and used.count(config.UPLOAD_CONNECTIONS // config.UPLOAD_PARALLEL_FILES) == 3   # (order of the threads is not fixed)


def test_one_failing_file_does_not_hold_up_the_others(env):
    for i in range(5):
        put(env.fs, f"/g{i}.txt", b"g" * (500 + i))
    env.tg.fail_uploads = 1                                                # the first upload attempt fails
    end = time.time() + 5
    while time.time() < end:
        env.up.dispatch()
        time.sleep(0.02)
        done = [env.meta.lookup(f"/g{i}.txt")["state"] == "uploaded" for i in range(5)]
        if sum(done) >= 4:
            break
    assert sum(done) >= 4                                                  # four went through while one backs off
    assert len(env.up._fail) == 1 and not env.up.stuck


def test_pause_stops_dispatch(env, tmp_path):
    flag = tmp_path / "paused"
    env.up.pause_path = flag
    put(env.fs, "/p.txt", b"p")
    flag.write_text("x")
    assert env.up.dispatch() == 0 and env.tg.uploads == []
    flag.unlink()
    finish(env)
    assert env.meta.lookup("/p.txt")["state"] == "uploaded"

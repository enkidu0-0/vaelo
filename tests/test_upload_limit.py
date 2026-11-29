"""Upload speed limit: the shared limiter, the setting, the Settings API, and that the bridge's upload waits on it."""
import asyncio
import os

from tgdrive import bridge as bridge_mod, settings, setup_app
from tgdrive.limiter import BURST_S, RateLimiter
from tests.test_setup_api import api  # noqa: F401  (fixture)


class Clock:
    """Fake time: sleeping moves the clock forward instead of waiting."""
    def __init__(self): self.t, self.slept = 1000.0, 0.0
    def now(self): return self.t
    async def sleep(self, s): self.t += s; self.slept += s


def run(aw):
    async def main(): return await aw() if callable(aw) else await aw
    return asyncio.new_event_loop().run_until_complete(main())


def test_no_limit_never_waits():
    c = Clock(); lim = RateLimiter(0, c.now, c.sleep)
    run(lambda: asyncio.gather(*(lim.acquire(512 * 1024) for _ in range(100))))
    assert c.slept == 0


def test_limit_spreads_bytes_over_time():
    c = Clock(); lim = RateLimiter(1_000_000, c.now, c.sleep)             # 1 MB/s
    async def go():
        for _ in range(20):
            await lim.acquire(500_000)                                     # 10 MB in total
    run(go())
    assert abs(c.slept - (10 - BURST_S - 0.5)) < 1e-6                     # 10 s, minus the 1 s burst, minus the last part's own 0.5 s


def test_parallel_uploads_share_one_limit():
    c = Clock(); lim = RateLimiter(2_000_000, c.now, c.sleep)
    async def one_file():
        for _ in range(10):
            await lim.acquire(400_000)
    run(lambda: asyncio.gather(*(one_file() for _ in range(4))))                  # 4 files x 4 MB = 16 MB at 2 MB/s
    assert abs(c.slept - (8 - BURST_S)) < 0.5


def test_rate_change_applies_to_the_next_part():
    c = Clock(); lim = RateLimiter(1_000_000, c.now, c.sleep)
    async def go():
        for _ in range(4): await lim.acquire(1_000_000)
        lim.rate = 0
        before = c.slept
        for _ in range(50): await lim.acquire(1_000_000)
        return before
    before = run(go())
    assert c.slept == before                                              # turned off: no more waiting


def test_setting_default_clamp_and_garbage(tmp_path, monkeypatch):
    monkeypatch.setattr(settings.paths, "APP_SUPPORT", tmp_path)
    assert settings.upload_limit_bytes() == 0                             # default: full speed
    settings.save(upload_limit_mbs=0.5); assert settings.upload_limit_bytes() == 500_000
    settings.save(upload_limit_mbs=-3); assert settings.upload_limit_bytes() == 0
    settings.save(upload_limit_mbs="x"); assert settings.upload_limit_bytes() == 0


def test_settings_api_reads_and_writes_the_limit(api):  # noqa: F811
    assert api.settings()["upload_limit_mbs"] == 0
    assert api.set_upload_limit(2)["ok"]
    s = api.settings()
    assert s["upload_limit_mbs"] == 2 and 2 in s["upload_limit_choices"]
    assert not api.set_upload_limit("fast")["ok"]


def test_bridge_upload_waits_on_the_limiter(tmp_path):
    """_upload_parts asks the limiter for every part before sending it."""
    asked = []

    class Lim:
        async def acquire(self, n): asked.append(n)

    class Client:
        async def __call__(self, req): return True

    b = bridge_mod.Bridge.__new__(bridge_mod.Bridge)
    b.client, b.upload_limit = Client(), Lim()
    async def no_senders(n): return []
    b._open_senders = no_senders
    f = tmp_path / "x.bin"; size = 3 * bridge_mod.PART + 10; f.write_bytes(os.urandom(size))
    run(b._upload_parts(f, "x.bin", connections=0))
    assert sum(asked) == size and len(asked) == 4

"""Extra upload connections are opened once, shared, replaced when broken and closed when idle."""
import asyncio
import os

from tgdrive import bridge as bridge_mod


class Sender:
    def __init__(self): self.up, self.sent = True, 0
    def is_connected(self): return self.up
    async def send(self, req): self.sent += 1; return True
    async def disconnect(self): self.up = False


def make(monkeypatch, tmp_path=None):
    b = bridge_mod.Bridge.__new__(bridge_mod.Bridge)
    opened = []

    async def open_senders(n):
        new = [Sender() for _ in range(n)]
        opened.extend(new)
        return new

    class Client:
        async def __call__(self, req): return True

    class NoLimit:
        async def acquire(self, n): pass
    b._open_senders, b.client, b.upload_limit = open_senders, Client(), NoLimit()
    return b, opened


def run(coro): return asyncio.new_event_loop().run_until_complete(coro)


def test_opened_once_and_shared(monkeypatch, tmp_path):
    b, opened = make(monkeypatch)
    f = tmp_path / "x.bin"; f.write_bytes(os.urandom(5 * bridge_mod.PART))

    async def go():
        await b._upload_parts(f, "x.bin", connections=4)
        await b._upload_parts(f, "x.bin", connections=4)
        await asyncio.gather(*(b._upload_parts(f, "x.bin", connections=1) for _ in range(4)))
    run(go())
    assert len(opened) == bridge_mod.UPLOAD_CONNECTIONS                       # not 4 per upload
    assert all(s.up for s in opened) and sum(s.sent for s in opened) == 6 * 5
    assert b._pool()["users"] == 0


def test_tiny_files_dont_open_connections_but_use_open_ones(monkeypatch, tmp_path):
    b, opened = make(monkeypatch)
    tiny = tmp_path / "t.bin"; tiny.write_bytes(b"x" * 100)
    big = tmp_path / "b.bin"; big.write_bytes(os.urandom(5 * bridge_mod.PART))

    async def go():
        await b._upload_parts(tiny, "t.bin", connections=4)
        assert opened == []
        await b._upload_parts(big, "b.bin", connections=4)
        before = sum(s.sent for s in opened)
        await b._upload_parts(tiny, "t.bin", connections=4)
        return before
    before = run(go())
    assert sum(s.sent for s in opened) == before + 1


def test_broken_connection_is_replaced(monkeypatch, tmp_path):
    b, opened = make(monkeypatch)
    f = tmp_path / "x.bin"; f.write_bytes(os.urandom(5 * bridge_mod.PART))

    async def go():
        await b._upload_parts(f, "x.bin", connections=4)
        opened[0].up = False
        await b._upload_parts(f, "x.bin", connections=4)
    run(go())
    assert len(opened) == bridge_mod.UPLOAD_CONNECTIONS + 1


def test_idle_connections_are_closed(monkeypatch, tmp_path):
    monkeypatch.setattr(bridge_mod, "POOL_IDLE_S", 0.05)
    monkeypatch.setattr(bridge_mod, "POOL_CHECK_S", 0.02)
    b, opened = make(monkeypatch)
    f = tmp_path / "x.bin"; f.write_bytes(os.urandom(5 * bridge_mod.PART))

    async def go():
        await b._upload_parts(f, "x.bin", connections=4)
        await asyncio.sleep(0.3)
    run(go())
    assert opened and not any(s.up for s in opened) and b._pool()["senders"] == []

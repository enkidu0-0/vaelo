"""Upload speed limit shared by every upload (the idea comes from Prism's token buckets).

All uploads run on the bridge's one asyncio loop, so one RateLimiter there caps the total. `rate` is bytes per second;
0 means no limit. It can be changed at any time (the daemon copies it from settings every few seconds); the new rate
applies from the next part.
"""
import asyncio
import time

BURST_S = 1.0          # up to this many seconds of unused allowance may be spent at once (smooths short pauses)


class RateLimiter:
    def __init__(self, rate: float = 0, clock=time.monotonic, sleep=asyncio.sleep):
        self.rate = rate
        self._clock, self._sleep = clock, sleep
        self._next = 0.0          # when the allowance already handed out runs out

    async def acquire(self, n: int) -> None:
        """Wait until `n` more bytes may be sent."""
        rate = self.rate
        if rate <= 0:
            self._next = 0.0
            return
        now = self._clock()
        start = max(self._next, now - BURST_S)
        self._next = start + n / rate
        wait = start - now
        if wait > 0:
            await self._sleep(wait)

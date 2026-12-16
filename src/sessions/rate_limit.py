"""One in-memory request clock shared by a family of Uvicorn workers."""

import asyncio
import multiprocessing
import os
import threading
import time
from contextlib import contextmanager

from curl_cffi.requests.exceptions import RequestException

# Leave 10 ms per rolling second for the time from a grant to dispatch.
WINDOW = 1.010
MAX_GRANT_AGE = 0.008


class StartBlocked(RequestException):
    """No upstream request was allowed to start."""


class SharedClock:
    """Create once in the parent and pass the same memory to each spawned worker."""

    def __init__(self, rps=None, *, shared=True):
        self.rps = int(os.getenv("ASOS_UK_RPS", "1")) if rps is None else rps
        if type(self.rps) is not int or not 1 <= self.rps <= 20:
            raise ValueError("ASOS_UK_RPS must be an integer between 1 and 20")
        ctx = multiprocessing.get_context("spawn")
        self.lock = ctx.Lock() if shared else threading.Lock()
        self.next_start = ctx.RawValue("d", 0)
        self.retry_at = ctx.RawValue("d", 0)
        self.stop = ctx.RawArray("c", 128)

    @contextmanager
    def locked(self):
        """Fail closed if a worker exits while holding the shared lock."""
        if not self.lock.acquire(timeout=0.25):
            raise StartBlocked("Shared rate limiter unavailable")
        try:
            yield
        finally:
            self.lock.release()

    def pause(self, *, reason=None, seconds=0):
        """Keep the first denial and the longest cooldown across workers."""
        with self.locked():
            if reason and not self.stop.value:
                self.stop.value = reason.encode("utf-8")[:127]
            self.retry_at.value = max(self.retry_at.value, time.monotonic() + seconds)

    def try_start(self):
        """Claim the next available start or return the time left to wait."""
        with self.locked():
            if self.stop.value:
                raise StartBlocked(self.stop.value.decode("utf-8", errors="replace"))
            now = time.monotonic()
            if now < self.retry_at.value:
                raise StartBlocked("Upstream Retry-After in effect")
            if now < self.next_start.value:
                return None, self.next_start.value - now
            self.next_start.value = now + WINDOW / self.rps
            return now, 0


class RateLimiter:
    """Queue tasks locally so only one waiter per worker competes for a start."""

    def __init__(self, clock: SharedClock):
        self.clock = clock
        self.lock = asyncio.Lock()

    async def start(self):
        """Release the process lock before sleeping, and discard stale grants."""
        async with self.lock:
            expired = 0
            while expired < 3:
                started, delay = self.clock.try_start()
                if started is None:
                    await asyncio.sleep(delay)
                elif time.monotonic() - started <= MAX_GRANT_AGE:
                    return started
                else:
                    expired += 1
            raise StartBlocked("Shared rate limiter repeatedly missed its start window")

"""One UK request clock for all workers using the same local SQLite file."""

import asyncio
import sqlite3
import time

from curl_cffi.requests.exceptions import RequestException

# Leave 10 ms per rolling second for the time from a grant to dispatch.
# If SQLite commits slowly, discard that slot instead of starting late.
WINDOW = 1.010
MAX_GRANT_AGE = 0.008


class StartBlocked(RequestException):
    """No upstream request was allowed to start."""


class RateLimiter:
    """Space starts across processes. Release the database lock before sleeping or downloading."""

    def __init__(self, rps, database):
        if type(rps) is not int or not 1 <= rps <= 20:
            raise ValueError("ASOS_UK_RPS must be an integer between 1 and 20")
        self.interval = WINDOW / rps
        self.lock = asyncio.Lock()
        self.db = sqlite3.connect(database, timeout=0.25, isolation_level=None)
        self.db.execute(
            """CREATE TABLE IF NOT EXISTS pacing (
                id INTEGER PRIMARY KEY, last_start REAL, retry_at REAL, stop TEXT
            )"""
        )
        self.db.execute("INSERT OR IGNORE INTO pacing VALUES (1, 0, 0, NULL)")

    def close(self):
        """Release this worker's connection without resetting other workers."""
        self.db.close()

    def pause(self, *, reason=None, seconds=0):
        """Keep the first denial and the longest Retry-After across workers."""
        self.db.execute(
            """UPDATE pacing SET stop = coalesce(stop, ?),
               retry_at = max(retry_at, ?) WHERE id = 1""",
            (reason, time.time() + seconds),
        )

    def _try_start(self):
        # Read the clock after obtaining the write lock so stale timestamps
        # cannot let two processes claim the same start.
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            last, retry_at, stop = self.db.execute(
                "SELECT last_start, retry_at, stop FROM pacing WHERE id = 1"
            ).fetchone()
            if stop:
                raise StartBlocked(stop)
            if time.time() < retry_at:
                raise StartBlocked("Upstream Retry-After in effect")

            now = time.monotonic()
            # A previous boot can leave a larger monotonic timestamp.
            if last <= now < last + self.interval:
                return None, last + self.interval - now
            self.db.execute("UPDATE pacing SET last_start = ? WHERE id = 1", (now,))
            return now, 0

    async def start(self):
        """Let one coroutine per worker compete for the next available start."""
        async with self.lock:
            expired = 0
            while expired < 3:
                try:
                    started, delay = self._try_start()
                except sqlite3.Error as exc:
                    raise StartBlocked("Shared rate limiter unavailable") from exc
                if started is None:
                    await asyncio.sleep(delay)
                elif time.monotonic() - started <= MAX_GRANT_AGE:
                    return started
                else:
                    expired += 1
            raise StartBlocked("Shared rate limiter repeatedly missed its start window")

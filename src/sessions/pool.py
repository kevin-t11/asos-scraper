"""Select a connection for each page and manage stalled sessions."""

import time
from contextlib import contextmanager

from curl_cffi.requests.exceptions import RequestException


class TransferPool:
    """One fixed upstream route. Isolate catalogue I/O from page congestion."""

    def __init__(self, pages, catalogue):
        if not pages:
            raise ValueError("At least one page session is required")
        self.pages = tuple(pages)
        self.catalogue = catalogue
        self.active = [0] * len(pages)
        self.used = [0] * len(pages)
        self.progress = [0.0] * len(pages)
        self.cooldown = [0.0] * len(pages)
        # A drained session must prove it can complete one real page before
        # it takes normal traffic. Older transfers cannot clear this state.
        self.recovering = [False] * len(pages)

    @contextmanager
    def lease(self, catalogue, event, tried_sessions=None):
        """Prefer healthy idle sessions and require a fast response after a stall."""
        if catalogue:
            event["pool"] = "catalogue"
            yield self.catalogue
            return
        # No await between choosing and accounting for the stream.
        now = time.monotonic()

        for n, active in enumerate(self.active):
            if active and now - self.progress[n] >= 3.0:
                self.recovering[n] = True

        def rank(n):
            waiting = self.recovering[n] and (
                self.active[n] > 0 or now < self.cooldown[n]
            )
            tried = tried_sessions is not None and n in tried_sessions
            # If every session is impaired, prefer the least loaded one.
            return waiting, tried, self.active[n], self.used[n]

        slot = min(range(len(self.pages)), key=rank)
        waiting, repeated, _, _ = rank(slot)
        probe = self.recovering[slot] and not waiting
        event.update(
            pool_repeat=repeated,
            pool_probe=probe,
        )
        if tried_sessions is not None:
            tried_sessions.add(slot)
        if not self.active[slot]:
            self.progress[slot] = now
        self.active[slot] += 1
        self.used[slot] += 1
        event["pool"] = f"page-{slot + 1}"
        try:
            yield self.pages[slot]
        except RequestException:
            # Prefer another connection for the same proxy while this one drains.
            self.recovering[slot] = True
            self.cooldown[slot] = time.monotonic() + 6.0
            raise
        else:
            finished = time.monotonic()
            self.progress[slot] = finished
            if probe:
                # Only this probe was admitted after the previous work drained.
                # A late response or HTTP error is insufficient proof of recovery.
                if (
                    finished - now < 3.0
                    and event.get("pool_response") == 200
                    and self.active[slot] == 1
                ):
                    self.recovering[slot] = False
                    self.cooldown[slot] = 0.0
                else:
                    self.cooldown[slot] = finished + 6.0
        finally:
            self.active[slot] -= 1

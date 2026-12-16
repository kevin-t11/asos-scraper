"""Shared UK request-start gate. Downloads proceed outside the scheduling lock."""

import asyncio
import logging
import os
import re
import time
from collections import Counter, deque
from contextlib import AsyncExitStack, asynccontextmanager, contextmanager
from email.utils import parsedate_to_datetime
from urllib.parse import urljoin, urlsplit

from curl_cffi import CurlHttpVersion, CurlMOpt, CurlOpt
from curl_cffi.requests import AsyncSession
from curl_cffi.requests.exceptions import RequestException

from product_stream import request_document

DENIAL_STATUSES = {401, 403, 429, 451}
logger = logging.getLogger(__name__)


def retry_seconds(value):
    """Convert HTTP Retry-After seconds or dates to a nonnegative delay."""
    try:
        return max(0, int(value))
    except ValueError:
        try:
            return max(0, parsedate_to_datetime(value).timestamp() - time.time())
        except (ValueError, OverflowError, TypeError):
            return 0


class StartBlocked(RequestException):
    """The shared scheduler refused a new upstream transfer."""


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


class Transport:
    """Schedule every upstream attempt, redirect and fallback on one shared clock."""

    def __init__(self, session, fallback=None, *, rps=None):
        self.fallback = fallback
        self.session = session
        self.pooled = isinstance(session, TransferPool)
        self.has_fallback = fallback is not None
        self.rps = int(os.getenv("ASOS_UK_RPS", "1")) if rps is None else rps
        if type(self.rps) is not int or not 1 <= self.rps <= 20:
            raise ValueError("ASOS_UK_RPS must be an integer between 1 and 20")
        self.interval = 1 / self.rps
        self.history = deque(maxlen=self.rps)
        self.lock = asyncio.Lock()
        self.next = time.monotonic()
        self.retry_at = 0
        self.stop = None
        self.first_restriction = None
        self.stats = Counter()
        self.events = deque(maxlen=32)
        self.stream_pages = os.getenv("ASOS_STREAM_PAGES", "1") == "1"

    def restrict(self, reason, event, response):
        """Latch the first denial for the worker without retaining cookies or bodies."""
        if self.stop:
            return
        self.stop = reason
        self.first_restriction = {
            "reason": reason,
            "received_unix_s": time.time(),
            "http_status": response.status_code,
            "fallback": event["fallback"],
            "resource": event["resource"],
        }
        # Only retain a bounded support reference, never cookies or a response body.
        for key in ("x-request-id", "x-correlation-id"):
            value = getattr(response, "headers", {}).get(key)
            if value and re.fullmatch(r"[a-zA-Z0-9_.:-]{1,128}", value):
                self.first_restriction[key] = value
                break

        logger.warning("Upstream requests paused %s", self.first_restriction)
        logger.debug("Recent upstream attempts %s", self.events)

    async def start(self):
        """Space starts evenly and enforce a rolling one-second limit."""
        async with self.lock:
            due = self.next
            if len(self.history) == self.rps:
                due = max(due, self.history[0] + 1.002)
            while not self.stop and due > time.monotonic():
                await asyncio.sleep(max(0, due - time.monotonic()))
            if self.stop:
                raise StartBlocked(self.stop)
            if time.monotonic() < self.retry_at:
                raise StartBlocked("Upstream Retry-After in effect")
            t = time.monotonic()
            self.history.append(t)
            self.next = t + self.interval
            return t

    async def get(
        self,
        url,
        *,
        use_fallback=False,
        transfer_timeout=10,
        tried_sessions=None,
        retry=False,
    ):
        """Follow at most three redirects, validating the origin before each transfer."""
        session = self.fallback if use_fallback else self.session
        for hop in range(4):
            parsed = urlsplit(url)
            if parsed.netloc != "www.asos.com" or parsed.scheme != "https":
                raise RequestException("Unexpected origin")
            path = parsed.path
            resource = path.rsplit("/", 1)[-1][:80]
            if path.startswith("/prd/"):
                kind = "id"
            elif path.endswith("/summaries"):
                kind = "summary"
            else:
                kind = resource if path.startswith("/api/") else "page"
            event = {
                "monotonic": await self.start(),
                "resource": resource,
                "kind": kind,
                "fallback": use_fallback,
            }
            self.events.append(event)
            if hop == 0:
                self.stats["requests"] += 1
                if retry:
                    self.stats["retries"] += 1
                    if use_fallback:
                        self.stats["proxy_retries"] += 1
            try:
                if isinstance(session, TransferPool):
                    catalogue = path.startswith("/api/product/catalogue/")
                    with session.lease(catalogue, event, tried_sessions) as selected:
                        r = await self.transfer(selected, url, path, transfer_timeout)
                        event["pool_response"] = r.status_code
                else:
                    r = await self.transfer(session, url, path, transfer_timeout)
            except RequestException as exc:
                # A response that failed mid-stream may still carry a denial.
                if getattr(exc.response, "status_code", None) in DENIAL_STATUSES:
                    self.restrict(
                        f"Access restriction HTTP {exc.response.status_code}",
                        event,
                        exc.response,
                    )
                    raise StartBlocked(self.stop) from exc
                raise
            event["status"] = r.status_code
            self.check_access(r, event)
            if r.status_code in (301, 302, 303, 307, 308) and r.headers.get("location"):
                url = urljoin(url, r.headers["location"])
                continue
            r.redirect_count = hop
            return r
        raise RequestException("Too many redirects")

    async def transfer(self, session, url, path, timeout):
        """Negotiate compressed HTML or JSON and stream only product documents."""
        api = path.startswith("/api/")
        options = {
            "timeout": timeout,
            "allow_redirects": False,
            "headers": {
                "Accept": "application/json"
                if api
                else "text/html,application/xhtml+xml;q=0.9",
                "Accept-Language": "en-GB",
                "User-Agent": "OlostepProductClient/2.8",
            },
            "accept_encoding": "gzip, deflate, br, zstd",
        }
        if self.stream_pages and not api and "/prd/" in path:
            response, _ = await request_document(session, url, **options)
            return response
        return await session.get(url, **options)

    def check_access(self, r, event):
        """Apply access restrictions and cooldowns to all sessions on this worker."""
        if r.status_code in DENIAL_STATUSES:
            self.restrict(f"Access restriction HTTP {r.status_code}", event, r)
        if r.status_code in (429, 503) and r.headers.get("retry-after"):
            delay = retry_seconds(r.headers["retry-after"])
            self.retry_at = max(self.retry_at, time.monotonic() + delay)
        if r.status_code == 200 and (
            b"<title>Access Denied" in r.content[:4096] or "captcha" in r.url.lower()
        ):
            self.restrict("Access restriction page", event, r)
            raise RequestException(self.stop)


def webshare_url(name):
    """Read a fixed proxy URL from the environment without logging credentials."""
    value = os.getenv(name)
    if not value:
        return None
    parsed = urlsplit(value)
    if (
        parsed.hostname != "p.webshare.io"
        or parsed.scheme not in {"https", "http"}
        or "{slot}" in value
    ):
        raise ValueError(f"{name} must be a fixed Webshare proxy URL")
    return value


def connection(proxy, lifetime=None):
    """Create an HTTP/2 client with bounded buffering for early stream termination."""
    options = {CurlOpt.NOPROXY: b""} if proxy else {CurlOpt.PROXY: b""}
    if os.getenv("ASOS_STREAM_PAGES", "1") == "1":
        options[CurlOpt.HTTP2_SETTINGS] = b"4:49152" if lifetime else b"4:16384"
    if lifetime:
        options[CurlOpt.MAXLIFETIME_CONN] = lifetime
        options[CurlOpt.PIPEWAIT] = 1
    client = AsyncSession(
        max_clients=64,
        trust_env=False,
        proxy=proxy,
        curl_options=options,
        http_version=CurlHttpVersion.V2TLS,
    )
    # Allow a replacement connection while the old one drains.
    if lifetime and client.acurl.setopt(CurlMOpt.MAX_HOST_CONNECTIONS, 2):
        raise RuntimeError("Cannot cap the per-session connection pool")
    return client


@asynccontextmanager
async def open_transport():
    """Open one direct session or a fixed Webshare pool with separate catalogue capacity."""
    primary = webshare_url("ASOS_PROXY_URL")
    backup = webshare_url("ASOS_FALLBACK_PROXY_URL")
    async with AsyncExitStack() as stack:

        async def open_session(proxy, lifetime=None):
            return await stack.enter_async_context(connection(proxy, lifetime))

        if primary and os.getenv("ASOS_POOL", "1") == "1":
            # Stagger connection renewal to avoid simultaneous reconnects.
            pages = [await open_session(primary, seconds) for seconds in (36, 44, 52)]
            session = TransferPool(pages, await open_session(primary, 160))
        else:
            session = await open_session(primary)
        fallback = await open_session(backup) if backup else None
        transport = Transport(session, fallback)
        try:
            yield transport
        finally:
            logger.info("ASOS worker totals %s", dict(transport.stats))

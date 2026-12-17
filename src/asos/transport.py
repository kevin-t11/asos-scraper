"""Shared UK request-start gate. Downloads proceed outside the scheduling lock."""

import logging
import os
import re
import time
from collections import Counter, deque
from contextlib import AsyncExitStack, asynccontextmanager
from email.utils import parsedate_to_datetime
from urllib.parse import urljoin, urlsplit

from curl_cffi import CurlHttpVersion, CurlMOpt, CurlOpt
from curl_cffi.requests import AsyncSession
from curl_cffi.requests.exceptions import RequestException

from src.asos.product_stream import request_document
from src.config import BASE, REVIEWS_PREFIX, webshare_url
from src.sessions.pool import TransferPool
from src.sessions.rate_limit import RateLimiter, SharedClock, StartBlocked

DENIAL_STATUSES = {401, 403, 429, 451}
logger = logging.getLogger("uvicorn.error.asos")


def retry_seconds(value):
    """Convert HTTP Retry-After seconds or dates to a nonnegative delay."""
    try:
        return max(0, int(value))
    except ValueError:
        try:
            return max(0, parsedate_to_datetime(value).timestamp() - time.time())
        except (ValueError, OverflowError, TypeError):
            return 0


class Transport:
    """Schedule every upstream attempt, redirect and fallback on one shared clock."""

    def __init__(
        self, session, fallback=None, *, direct_reviews=None, rps=None, clock=None
    ):
        self.direct_reviews = direct_reviews
        self.fallback = fallback
        self.session = session
        self.pooled = isinstance(session, TransferPool)
        self.has_fallback = fallback is not None
        self.clock = clock if clock is not None else SharedClock(rps, shared=False)
        self.limiter = RateLimiter(self.clock)
        self.stop = None
        self.first_restriction = None
        self.stats = Counter()
        self.events = deque(maxlen=32)
        self.stream_pages = os.getenv("ASOS_STREAM_PAGES", "1") == "1"

    def restrict(self, reason, event, response):
        """Share the first denial across workers without retaining cookies or bodies."""
        if self.stop:
            return
        self.clock.pause(reason=reason)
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

    def record_transfer(self, kind, response):
        """Count curl body bytes on every hop, including partial transfers."""
        size = getattr(response, "download_size", 0) or 0
        self.stats["download_bytes"] += size
        self.stats[kind + "_bytes"] += size
        if response is not None:
            self.stats[f"http_{response.status_code}"] += 1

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
        # Pin every redirect of a review lookup to the selected route.
        if self.direct_reviews is not None and url.startswith(BASE + REVIEWS_PREFIX):
            session = self.session if use_fallback else self.direct_reviews
        else:
            session = self.fallback if use_fallback else self.session
        for hop in range(4):
            try:
                parsed = urlsplit(url)
            except ValueError as exc:
                raise RequestException("Invalid upstream URL") from exc
            if parsed.netloc != "www.asos.com" or parsed.scheme != "https":
                raise RequestException("Unexpected origin")
            path = parsed.path
            resource = path.rsplit("/", 1)[-1][:80]
            if path.startswith("/prd/"):
                kind = "id"
            elif path.endswith("/summaries"):
                kind = "summary"
            elif path.endswith("/stockprice"):
                kind = "stock"
            elif path.startswith("/api/product/reviews/"):
                kind = "reviews"
            elif path.startswith("/search/"):
                kind = "search"
            else:
                kind = "page"
            event = {
                "monotonic": await self.limiter.start(),
                "resource": resource,
                "kind": kind,
                "fallback": use_fallback,
            }
            self.events.append(event)
            self.stats["starts"] += 1
            self.stats[kind + "_starts"] += 1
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
                self.stats["transfer_errors"] += 1
                self.record_transfer(kind, exc.response)
                # A response that failed mid-stream may still carry a cooldown.
                if exc.response is not None:
                    self.check_access(exc.response, event)
                    if self.stop:
                        raise StartBlocked(self.stop) from exc
                    if exc.response.status_code == 503 and exc.response.headers.get(
                        "retry-after"
                    ):
                        raise StartBlocked("Upstream Retry-After in effect") from exc
                raise
            self.record_transfer(kind, r)
            event["status"] = r.status_code
            self.check_access(r, event)
            if r.status_code in (301, 302, 303, 307, 308) and r.headers.get("location"):
                try:
                    url = urljoin(url, r.headers["location"])
                except ValueError as exc:
                    raise RequestException("Invalid upstream redirect") from exc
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
            response, stopped = await request_document(session, url, **options)
            if stopped:
                self.stats["stream_stops"] += 1
            return response
        return await session.get(url, **options)

    def check_access(self, r, event):
        """Apply access restrictions and cooldowns across all worker sessions."""
        if r.status_code in DENIAL_STATUSES:
            self.restrict(f"Access restriction HTTP {r.status_code}", event, r)
        if r.status_code in (429, 503) and r.headers.get("retry-after"):
            delay = retry_seconds(r.headers["retry-after"])
            self.clock.pause(seconds=delay)
        if r.status_code == 200 and (
            re.search(
                rb"<title[^>]*>\s*Access Denied\b", r.content[:4096], re.IGNORECASE
            )
            or "captcha" in urlsplit(r.url).path.lower()
        ):
            self.restrict("Access restriction page", event, r)
            raise StartBlocked(self.stop)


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
async def open_transport(clock=None):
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
        direct_reviews = None
        if primary and os.getenv("ASOS_REVIEWS_DIRECT") == "1":
            direct_reviews = await open_session(None)
        transport = Transport(
            session, fallback, direct_reviews=direct_reviews, clock=clock
        )
        try:
            yield transport
        finally:
            logger.info("ASOS worker totals %s", dict(transport.stats))

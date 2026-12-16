"""UK storefront lookups, response caching and bounded retries."""

import asyncio
import json
import os
import re
import time
from collections import OrderedDict
from inspect import isawaitable
from urllib.parse import urlencode, urlsplit

from curl_cffi import CurlECode
from curl_cffi.requests.exceptions import ConnectionError, RequestException, Timeout

from src.asos.catalogue import CatalogueRows, compact_product, fetch_batch
from src.asos.transport import Transport
from src.config import BASE, COMPACT_BATCH_SIZE
from src.errors import MissingPrice, SourceError
from src.parsers.product import product, stock_path
from src.parsers.reviews import review_page
from src.parsers.search import search
from src.sessions.rate_limit import StartBlocked

TRANSIENT_STATUS = {500, 502, 503, 504}


class ProductService:
    """Share in-flight lookups even when reuse of completed results is disabled."""

    def __init__(self, session: Transport):
        self.session = session
        self.cache = OrderedDict()
        self.pending = {}
        self.paths = OrderedDict()
        self.cache_enabled = os.getenv("ASOS_DISABLE_CACHE") != "1"
        self.backup = session.has_fallback
        self.timeouts = (8, 12, 16) if session.pooled and not self.backup else (10, 10)
        self.gate = asyncio.Semaphore(88 if session.pooled else 60)
        self.catalogue_gate = asyncio.Semaphore(4)
        self.stats = session.stats
        self.catalogue = CatalogueRows(self)

    async def close(self):
        """Cancel shared work before closing its HTTP sessions."""
        tasks = [*self.pending.values(), *self.catalogue.tasks]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def get(self, path, parser, ttl, key=None):
        """Serve a fresh cache entry or join the outstanding task for this key."""
        key = key or path
        cached = self.cache.get(key) if self.cache_enabled else None
        if cached and cached[0] > time.monotonic():
            self.stats["cache_hits"] += 1
            self.cache.move_to_end(key)
            return cached[1]
        if key not in self.pending:
            task = asyncio.create_task(self.load(path, parser, ttl, key))
            self.pending[key] = task

            def done(t):
                self.pending.pop(key, None)
                if not t.cancelled():
                    t.exception()

            task.add_done_callback(done)
        else:
            self.stats["coalesced"] += 1
        return await asyncio.shield(self.pending[key])

    async def request(self, path):
        """Retry transient errors within the same rate limit, never after a denial."""
        gate = (
            self.catalogue_gate
            if path.startswith("/api/product/catalogue/")
            else self.gate
        )
        tried = set()
        fallback = False
        for attempt, timeout in enumerate(self.timeouts):
            if attempt:
                self.stats["retry_decisions"] += 1
                await asyncio.sleep(0.2 * attempt)
            last = attempt == len(self.timeouts) - 1
            try:
                async with gate:
                    response = await self.session.get(
                        BASE + path,
                        use_fallback=fallback,
                        transfer_timeout=timeout,
                        tried_sessions=tried,
                        retry=attempt > 0,
                    )
            except StartBlocked as exc:
                self.stats["blocked_starts"] += 1
                raise SourceError(f"Upstream request paused: {exc}", 503) from exc
            except (Timeout, ConnectionError) as exc:
                if last:
                    raise SourceError(
                        "Upstream timeout or connection failure", 504
                    ) from exc
                fallback = self.backup
                continue
            except RequestException as exc:
                dropped = exc.code in (CurlECode.HTTP2, CurlECode.HTTP2_STREAM)
                if (
                    self.session.pooled
                    and not self.backup
                    and not last
                    and dropped
                    and not getattr(exc.response, "status_code", 0)
                ):
                    continue
                raise SourceError("Upstream transport error") from exc
            self.stats["redirects"] += response.redirect_count
            status = response.status_code
            if status == 200:
                return response
            if status == 404:
                raise SourceError("Resource not found", 404)
            if (
                status in TRANSIENT_STATUS
                and not attempt
                and not response.headers.get("retry-after")
            ):
                continue
            raise SourceError(f"Upstream returned HTTP {status}", 503)

    async def load(self, path, parser, ttl, key):
        """Parse after releasing the transfer slot so a stock lookup cannot deadlock."""
        r = await self.request(path)
        try:
            value = parser(r)
            if isawaitable(value):
                value = await value
        except (KeyError, AttributeError, ValueError, TypeError, IndexError) as exc:
            raise SourceError("Unexpected ASOS response format") from exc
        if not ttl or not self.cache_enabled:
            return value
        self.cache[key] = (time.monotonic() + ttl, value)
        self.cache.move_to_end(key)
        if len(self.cache) > 256:
            self.cache.popitem(last=False)
        return value

    async def find(self, q, page):
        """Read one search page and save verified product paths."""
        path = "/search/?" + urlencode({"q": q, "page": page})
        result = await self.get(path, lambda r: search(r.text, page), 30)
        for card in result["products"]:
            self.remember(card["product_id"], card["url"])
        return result

    @staticmethod
    def canonical(pid, url):
        """Only accept storefront paths that end with the requested ID."""
        parsed = urlsplit(url)
        if parsed.netloc == "www.asos.com" and re.fullmatch(
            r"/[a-zA-Z0-9/_%-]+/prd/" + re.escape(pid), parsed.path
        ):
            return parsed.path
        return None

    def remember(self, pid, url):
        """Retain a bounded list of canonical URLs while caching is enabled."""
        path = self.canonical(pid, url)
        if path and self.cache_enabled:
            self.paths[pid] = path
            self.paths.move_to_end(pid)
            if len(self.paths) > 5000:
                self.paths.popitem(last=False)

    async def details(self, pid, resolved=None):
        """Read full details and embedded reviews, recovering stale paths and missing prices."""
        short = "/prd/" + pid
        path = resolved or self.paths.get(pid, short)

        async def parse(r):
            html = r.text
            try:
                return product(html, pid, r.url)
            except MissingPrice:
                target = stock_path(html, pid)
                if not target:
                    raise
                self.stats["stock_fallbacks"] += 1
                rows = await self.get(target, lambda res: json.loads(res.content), 15)
                return product(html, pid, r.url, stock_rows=rows)

        try:
            result = await self.get(path, parse, 60, key=short)
        except SourceError as exc:
            if path == short or exc.status != 404:
                raise
            self.paths.pop(pid, None)
            result = await self.get(short, parse, 60)
        self.remember(pid, result[0]["url"])
        return result

    async def reviews(self, pid, offset):
        """Request a ten-review page at an absolute offset."""
        query = urlencode(
            {
                "offset": offset,
                "limit": 10,
                "include": "Products",
                "store": "COM",
                "lang": "en-GB",
                "filteredStats": "reviews",
                "sort": "relevancy:a1",
            }
        )
        path = "/api/product/reviews/v1/products/" + pid + "?" + query
        return await self.get(
            path, lambda r: review_page(json.loads(r.content), pid, offset), 120
        )

    async def collect(self, pid, mode, limit, resolved=None):
        """Combine details and reviews while retaining partial pagination errors."""
        if mode == "details":
            return (await self.details(pid, resolved))[0]
        result = {"product_id": pid}
        rows = []
        total = None
        if mode == "expanded":
            details, rows = await self.details(pid)
            result["details"] = details
            total = details["review_count"]
        if total is None or (total and not rows):
            first = await self.reviews(pid, 0)
            rows, total = first["reviews"], first["total"]
        target = min(limit, total)
        offset = len(rows)
        unique = {r["review_id"]: r for r in rows}
        error = None
        while offset < target:
            offsets = range(offset, min(offset + 30, target), 10)
            pages = await asyncio.gather(
                *(self.reviews(pid, i) for i in offsets), return_exceptions=True
            )
            for pg in pages:
                if isinstance(pg, SourceError):
                    error = pg.message
                    break
                if isinstance(pg, BaseException):
                    raise pg
                if pg["offset"] != offset or pg["total"] != total or not pg["reviews"]:
                    error = "Review listing changed during pagination"
                    break
                unique.update((r["review_id"], r) for r in pg["reviews"])
                offset += len(pg["reviews"])
            if error:
                break
        items = list(unique.values())[:target]
        if len(items) < target and not error:
            error = "Duplicate or missing reviews"
        result.update(
            reviews=items,
            total_reviews=total,
            complete=len(items) == total and not error,
            next_offset=len(items) if len(items) < total else None,
            error=error,
        )
        return result

    async def prepare_compact(self, ids):
        """Join catalogue and stock rows by ID, isolating failures to their group."""
        unique = list(dict.fromkeys(ids))
        cards, stock, errors = {}, {}, {}
        for start in range(0, len(unique), COMPACT_BATCH_SIZE):
            batch = unique[start : start + COMPACT_BATCH_SIZE]
            try:
                products, inventory = await fetch_batch(self, batch, need_stock=True)
                cards.update(products)
                stock.update(inventory)
            except SourceError as exc:
                errors.update(dict.fromkeys(batch, exc))

        async def lookup(pid):
            if pid in errors:
                raise errors[pid]
            return compact_product(pid, cards.get(pid), stock.get(pid))

        return lookup

    async def prepare_full(self, group):
        """Resolve paths for this group even when the per-worker cache is off."""
        paths = {}
        unknown = [
            pid
            for pid in group
            if pid not in self.paths and "/prd/" + pid not in self.cache
        ]
        if len(unknown) >= 3:
            try:
                cards, _ = await fetch_batch(self, unknown, need_stock=False)
                for pid, row in cards.items():
                    if isinstance(row.get("pdpUrl"), str):
                        paths[pid] = self.canonical(pid, row["pdpUrl"])
            except SourceError:
                # Unresolved products can still use their short URL through the same gate.
                pass

        async def lookup(pid):
            details = await self.collect(pid, "details", 0, resolved=paths.get(pid))
            return {**details, "country": "GB"}

        return lookup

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

from src.asos.catalogue import CatalogueRows, compact_product
from src.asos.transport import Transport
from src.config import BASE, REVIEWS_PREFIX
from src.errors import MissingPrice, SourceError
from src.parsers.product import datasets, product, stock_path
from src.parsers.reviews import review_page
from src.parsers.search import search
from src.schemas import (
    DEFAULT_REVIEW_LIMIT,
    DEFAULT_REVIEW_SORT,
    MAX_REVIEW_PAGE,
    ReviewLimit,
    ReviewSort,
)
from src.sessions.rate_limit import StartBlocked

# Keep up to 1,024 ten-review pages per worker. Larger review pages consume
# proportionally more of the same budget. Empty pages still take one slot.
REVIEW_CACHE_BUDGET = 10240
REVIEW_SORT = {"recent": "submissiontime:desc", "relevance": "relevancy:a1"}
TRANSIENT_STATUS = {500, 502, 503, 504}
FORMAT_ERRORS = (
    KeyError,
    AttributeError,
    ValueError,
    TypeError,
    IndexError,
    RecursionError,
)


class ProductService:
    """Share in-flight lookups even when reuse of completed results is disabled."""

    def __init__(self, session: Transport):
        self.session = session
        self.cache = OrderedDict()
        self.review_cache = OrderedDict()
        self.review_weight = 0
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
        cache = self.review_cache if path.startswith(REVIEWS_PREFIX) else self.cache
        cached = cache.get(key) if self.cache_enabled else None
        if cached and cached[0] > time.monotonic():
            self.stats["cache_hits"] += 1
            cache.move_to_end(key)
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
        direct_review = (
            path.startswith(REVIEWS_PREFIX) and self.session.direct_reviews is not None
        )
        # When opted in, the configured primary proxy backs up direct reviews.
        backup = direct_review or self.backup
        timeouts = (10, 10) if direct_review else self.timeouts
        tried = set()
        fallback = False
        for attempt, timeout in enumerate(timeouts):
            if attempt:
                self.stats["retry_decisions"] += 1
                await asyncio.sleep(0.2 * attempt)
            last = attempt == len(timeouts) - 1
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
                fallback = backup
                continue
            except RequestException as exc:
                dropped = exc.code in (CurlECode.HTTP2, CurlECode.HTTP2_STREAM)
                if (
                    (direct_review or (self.session.pooled and not backup))
                    and not last
                    and dropped
                    and not getattr(exc.response, "status_code", 0)
                ):
                    fallback = direct_review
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
        except FORMAT_ERRORS as exc:
            raise SourceError("Unexpected ASOS response format") from exc
        if not ttl or not self.cache_enabled:
            return value
        if path.startswith(REVIEWS_PREFIX):
            previous = self.review_cache.pop(key, None)
            if previous:
                self.review_weight -= previous[2]
            weight = max(10, len(value["reviews"]))
            self.review_cache[key] = (time.monotonic() + ttl, value, weight)
            self.review_weight += weight
            while self.review_weight > REVIEW_CACHE_BUDGET:
                _, evicted = self.review_cache.popitem(last=False)
                self.review_weight -= evicted[2]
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
        try:
            parsed = urlsplit(url)
        except ValueError:
            return None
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
            values = getattr(r, "pdp_values", None)
            if values is None:
                values = datasets(r.text)
            try:
                result = product(values, pid, r.url)
            except MissingPrice:
                target = stock_path(r.text, pid)
                if not target:
                    raise
                self.stats["stock_fallbacks"] += 1
                try:
                    rows = await self.get(
                        target, lambda res: json.loads(res.content), 15
                    )
                except SourceError as exc:
                    if exc.status == 404:
                        raise MissingPrice() from exc
                    raise
                result = product(values, pid, r.url, stock_rows=rows)
            missing = result[0].get("missing_inventory_variant_ids")
            if missing:
                self.stats["missing_inventory_variants"] += len(missing)
            return result

        try:
            result = await self.get(path, parse, 60, key=short)
        except SourceError as exc:
            if path == short or exc.status != 404:
                raise
            self.paths.pop(pid, None)
            result = await self.get(short, parse, 60)
        self.remember(pid, result[0]["url"])
        return result

    async def reviews(
        self,
        pid,
        offset,
        limit: ReviewLimit = DEFAULT_REVIEW_LIMIT,
        *,
        sort: ReviewSort = DEFAULT_REVIEW_SORT,
    ):
        """Combine bounded upstream pages while preserving the first page's metadata."""
        size = MAX_REVIEW_PAGE if limit == "all" else min(limit, MAX_REVIEW_PAGE)
        first = await self._review_page(pid, offset, size, sort=sort)
        total = first["total"]
        stop = total if limit == "all" else min(offset + limit, total)
        items, next_offset, error = await self._extend_reviews(
            pid, first["reviews"], offset, stop, total, sort
        )
        result = {**first, "reviews": items, "next_offset": next_offset}
        if error:
            result["error"] = error
        return result

    async def _review_page(self, pid, offset, limit, *, sort):
        """Request one review page at an absolute offset."""
        query = urlencode(
            {
                "offset": offset,
                "limit": limit,
                "include": "Products",
                "store": "COM",
                "lang": "en-GB",
                "filteredStats": "reviews",
                "sort": REVIEW_SORT[sort],
            }
        )
        path = REVIEWS_PREFIX + pid + "?" + query
        return await self.get(
            path, lambda r: review_page(json.loads(r.content), pid, offset, limit), 120
        )

    async def collect(
        self, pid, mode, limit, resolved=None, *, sort: ReviewSort = DEFAULT_REVIEW_SORT
    ):
        """Combine details and reviews while retaining partial pagination errors."""
        if mode == "details":
            return (await self.details(pid, resolved))[0]
        result = {"product_id": pid}
        rows = []
        total = None
        if mode == "expanded":
            details, embedded = await self.details(pid, resolved)
            # Page previews are relevance-ranked. Mixing them into chronological
            # pages would skip the newest reviews and corrupt continuation offsets.
            if sort == "relevance":
                rows = embedded
            result["details"] = details
            total = details["review_count"]
        if total is None or (total and not rows):
            try:
                first = await self._review_page(
                    pid, 0, min(limit, MAX_REVIEW_PAGE), sort=sort
                )
            except SourceError as exc:
                if mode != "expanded":
                    raise
                return {
                    **result,
                    "reviews": rows[:limit],
                    "total_reviews": total,
                    "complete": False,
                    "next_offset": len(rows[:limit]),
                    "error": exc.message,
                }
            rows, total = first["reviews"], first["total"]
        items, next_offset, error = await self._extend_reviews(
            pid, rows, 0, min(limit, total), total, sort
        )
        result.update(
            reviews=items,
            total_reviews=total,
            complete=len(items) == total and not error,
            next_offset=next_offset,
            error=error,
        )
        return result

    async def _extend_reviews(self, pid, rows, start, target, total, sort):
        """Read up to an absolute stop offset, keeping at most three pages in flight."""
        rows = rows[: max(0, target - start)]
        offset = start + len(rows)
        unique = {r["review_id"]: r for r in rows}
        error = "Duplicate or missing reviews" if len(unique) != len(rows) else None
        while offset < target and not error:
            offsets = range(
                offset, min(offset + 3 * MAX_REVIEW_PAGE, target), MAX_REVIEW_PAGE
            )
            pages = await asyncio.gather(
                *(
                    self._review_page(
                        pid, i, min(MAX_REVIEW_PAGE, target - i), sort=sort
                    )
                    for i in offsets
                ),
                return_exceptions=True,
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
                page_rows = pg["reviews"][: target - offset]
                unique.update((r["review_id"], r) for r in page_rows)
                offset += len(page_rows)
                if len(unique) != offset - start:
                    error = "Duplicate or missing reviews"
                    break
        return list(unique.values()), offset if offset < total else None, error

    async def summaries(self, ids):
        cards = await self.catalogue.read("summary", ids)
        for pid, row in cards.items():
            if isinstance(row, dict) and isinstance(row.get("pdpUrl"), str):
                self.remember(pid, row["pdpUrl"])
        return cards

    async def prepare_compact(self, ids, *, stock_only=False):
        """Skip inventory for missing summaries and isolate errors to their IDs."""
        cards = {} if stock_only else await self.summaries(ids)
        matched = (
            ids
            if stock_only
            else [
                pid
                for pid, card in cards.items()
                if isinstance(card, dict) and card.get("name")
            ]
        )
        stock = await self.catalogue.read("stock", matched)

        async def lookup(pid):
            card, row = cards.get(pid), stock.get(pid)
            for value in (card, row):
                if isinstance(value, SourceError):
                    raise SourceError(value.message, value.status)
            if stock_only:
                if row is None:
                    raise SourceError("No matching inventory for this product")
                return row
            try:
                return compact_product(pid, card, row)
            except FORMAT_ERRORS as exc:
                self.catalogue.cache.pop(("summary", pid), None)
                raise SourceError("Unexpected catalogue row format") from exc

        return lookup

    async def resolve_paths(self, group):
        """Resolve cold IDs once even when the per-worker cache is off."""
        now = time.monotonic()
        unknown = [
            pid
            for pid in dict.fromkeys(group)
            if pid not in self.paths
            and "/prd/" + pid not in self.pending
            and self.cache.get("/prd/" + pid, (0,))[0] <= now
        ]
        if len(unknown) < 3:
            return {}
        # Missing summaries and catalogue failures can use the short URL.
        cards = await self.summaries(unknown)
        return {
            pid: self.canonical(pid, row["pdpUrl"])
            for pid, row in cards.items()
            if isinstance(row, dict) and isinstance(row.get("pdpUrl"), str)
        }

    async def prepare_full(self, group):
        paths = await self.resolve_paths(group)

        async def lookup(pid):
            details = await self.collect(pid, "details", 0, resolved=paths.get(pid))
            return {**details, "country": "GB"}

        return lookup

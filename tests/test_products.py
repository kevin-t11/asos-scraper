"""Offline regression tests exercising the routes with a simulated storefront."""

import asyncio
import json
import unittest
from collections import Counter
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlsplit

from src.config import BASE
from src.errors import SourceError
from src.parsers.reviews import review_page
from src.routes.details import get_product_details
from src.routes.expanded import get_expanded_products
from src.schemas import DetailRequests, ExpandedRequests
from src.services.products import ProductService


def stock(pid):
    return {
        "productId": int(pid),
        "isInStock": True,
        "productPrice": {"current": {"value": 12}, "currency": "GBP"},
        "variants": [{"id": 42, "isInStock": True}],
    }


def page(pid, inventory=None):
    values = {
        "product": {
            "id": pid,
            "productCode": "100",
            "name": "Tee",
            "variants": [{"variantId": "42"}],
        },
        "ratings": {"totalReviewCount": 0},
        "productDescription": {"productDescription": "<p>Blue</p>"},
        "breadcrumbsData": [],
        "stockPriceResponse": [stock(pid)] if inventory is None else inventory,
    }
    return (
        "<script>"
        + "".join(
            f"window.asos.pdp.config.{key} = {json.dumps(value)};"
            for key, value in values.items()
        )
        + "</script>"
    )


class Storefront:
    has_fallback = pooled = False

    def __init__(self):
        self.calls = []
        self.stats = Counter()
        self.failed = set()
        self.missing = set()
        self.malformed = set()
        self.active = self.peak = 0

    async def get(self, url, **kwargs):
        request = urlsplit(url)
        kind = request.path.rsplit("/", 1)[-1]
        ids = parse_qs(request.query).get("productIds", [""])[0].split(",")
        self.calls.append((kind, ids))
        self.active += 1
        self.peak = max(self.peak, self.active)
        await asyncio.sleep(0)
        self.active -= 1
        if kind == "summaries":
            rows = [
                {"id": int(pid), "name": "Tee", "pdpUrl": f"{BASE}/brand/tee/prd/{pid}"}
                for pid in ids
                if pid not in self.missing
            ]
        elif kind == "stockprice":
            if self.failed.intersection(ids):
                raise SourceError("Inventory unavailable", 503)
            rows = [stock(pid) for pid in ids]
            for row in rows:
                if str(row["productId"]) in self.malformed:
                    row["variants"] = [None]
        else:
            if request.path.startswith("/prd/"):
                raise AssertionError("Unexpected short URL")
            return SimpleNamespace(
                text=page(kind), url=url, status_code=200, redirect_count=0
            )
        return SimpleNamespace(
            content=json.dumps(rows).encode(), status_code=200, redirect_count=0
        )


class Products(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.http = Storefront()
        self.store = ProductService(self.http)
        self.store.cache_enabled = False
        self.addAsyncCleanup(self.store.close)
        self.request = SimpleNamespace(
            app=SimpleNamespace(state=SimpleNamespace(store=self.store))
        )

    async def details(self, ids, view="compact"):
        response = await get_product_details(
            self.request, DetailRequests(product_ids=ids, view=view)
        )
        return response.status_code, json.loads(response.body)

    async def test_1000_compact_with_duplicate(self):
        ids = [*range(1, 1001), 1]
        code, data = await self.details(ids)
        self.assertEqual(code, 200)
        self.assertEqual([i["product_id"] for i in data["items"]], list(map(str, ids)))
        self.assertEqual(
            Counter(k for k, _ in self.http.calls), {"summaries": 10, "stockprice": 10}
        )
        self.assertLessEqual(self.http.peak, 4)
        self.assertGreater(self.http.peak, 1)
        self.assertTrue(all(len(batch) == 100 for _, batch in self.http.calls))

    async def test_stock_only_and_warm_compact(self):
        self.store.cache_enabled = True
        code, data = await self.details([1, 2], "stock")
        self.assertEqual(code, 200)
        self.assertEqual(data["mode"], "stock")
        self.assertNotIn("name", data["items"][0]["data"])
        self.assertEqual(data["items"][0]["data"]["price"], 12)
        self.assertEqual(self.http.calls, [("stockprice", ["1", "2"])])
        await self.details([1, 2])
        await self.details([2, 1])
        self.assertEqual(len(self.http.calls), 2)

    async def test_coalescing_keeps_stock_batches_bounded(self):
        await asyncio.gather(
            self.details(list(range(1, 76)), "stock"),
            self.details(list(range(51, 151)), "stock"),
        )
        self.assertEqual(len(self.http.calls), 2)
        self.assertEqual(
            {pid for _, ids in self.http.calls for pid in ids},
            set(map(str, range(1, 151))),
        )
        self.assertEqual(self.http.stats["catalogue_shared"], 25)
        self.assertEqual(sorted(len(batch) for _, batch in self.http.calls), [50, 100])

    async def test_partial_inventory_failure_and_missing_summary(self):
        self.http.failed.add("1")
        self.http.missing.add("101")
        self.http.malformed.add("102")
        code, data = await self.details(list(range(1, 104)))
        self.assertEqual(code, 207)
        self.assertEqual(
            [r.get("status", 200) for r in data["items"]], [503] * 100 + [404, 502, 200]
        )
        self.assertFalse(
            any("101" in ids for k, ids in self.http.calls if k == "stockprice")
        )

    async def test_malformed_stock_is_not_cached(self):
        self.store.cache_enabled = True
        self.http.malformed.add("1")
        code, _ = await self.details([1])
        self.assertEqual(code, 502)
        self.http.malformed.clear()
        code, _ = await self.details([1])
        self.assertEqual(code, 200)
        self.assertEqual(
            [k for k, _ in self.http.calls], ["summaries", "stockprice", "stockprice"]
        )

    async def test_listed_size_without_inventory_is_flagged_not_sold_out(self):
        record = stock("1")
        record["variants"] = [{"id": 99, "isInStock": False}]
        self.store.request = AsyncMock(
            return_value=SimpleNamespace(
                text=page("1", [record]),
                url=BASE + "/brand/prd/1",
            )
        )
        details, _ = await self.store.details("1")
        self.assertEqual(details["missing_inventory_variant_ids"], ["42"])
        self.assertIsNone(details["variants"][0]["in_stock"])
        self.assertIsNone(details["variants"][0]["price"])
        self.assertEqual(self.http.stats["missing_inventory_variants"], 1)
        self.store.request.assert_awaited_once()

    async def test_stock_404_does_not_redownload_product_page(self):
        html = (
            page("1", [])
            + "stockPriceApiUrl = '/api/product/catalogue/v4/stockprice?productIds=1&keyStoreDataversion=v1'"
        )
        self.store.request = AsyncMock(
            side_effect=[
                SimpleNamespace(text=html, url=BASE + "/brand/prd/1"),
                SourceError("Resource not found", 404),
            ]
        )
        with self.assertRaises(SourceError) as err:
            await self.store.details("1", "/brand/prd/1")
        self.assertEqual(err.exception.status, 502)
        self.assertEqual(self.store.request.await_count, 2)

    async def test_expanded_resolves_cold_ids_once(self):
        for pid in ("1", "2", "3"):
            self.store.cache["/prd/" + pid] = (0, None)
        response = await get_expanded_products(
            self.request, ExpandedRequests(product_ids=[1, 2, 3, 1])
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(self.http.calls), 4)
        self.assertEqual(self.http.calls[0], ("summaries", ["1", "2", "3"]))
        row = json.loads(response.body)["items"][0]["data"]
        self.assertTrue(row["details"]["variants"][0]["in_stock"])
        self.assertTrue(row["complete"])

    async def test_first_review_failure_preserves_details(self):
        self.store.details = AsyncMock(return_value=({"review_count": 3}, []))
        self.store._review_page = AsyncMock(side_effect=SourceError("Unavailable"))
        data = await self.store.collect("1", "expanded", 3)
        self.assertEqual(data["details"]["review_count"], 3)
        self.assertEqual(data["next_offset"], 0)
        self.assertEqual(data["error"], "Unavailable")

    async def test_resume_counts_consumed_rows_after_duplicates(self):
        self.store.details = AsyncMock(
            return_value=({"review_count": 8}, [{"review_id": "1"}])
        )
        self.store._review_page = AsyncMock(
            return_value={
                "total": 8,
                "offset": 1,
                "reviews": [{"review_id": str(i)} for i in [1, 2, 3, 4, 5, 6, 7]],
            }
        )
        data = await self.store.collect("1", "expanded", 3)
        self.assertEqual(data["next_offset"], 3)
        self.assertEqual(len(data["reviews"]), 2)
        self.assertTrue(data["error"])

    def test_rejects_inconsistent_page(self):
        for count, offset in [(False, 0), (0, 0), (4, 2)]:
            with self.assertRaises(SourceError):
                review_page(
                    {
                        "offset": offset,
                        "totalResults": count,
                        "results": [{"id": 9, "rating": 4}],
                    },
                    "1",
                    0,
                )

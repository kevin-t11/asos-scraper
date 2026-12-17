"""Review pagination, metadata and ordered batch regression tests."""

import json
import unittest
from collections import Counter
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlsplit

from pydantic import ValidationError

from src.errors import SourceError
from src.parsers.reviews import review_page
from src.routes.reviews import get_product_reviews, product_reviews
from src.schemas import ReviewRequests
from src.services.products import ProductService


class ReviewTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.store = ProductService(
            SimpleNamespace(has_fallback=False, pooled=False, stats=Counter())
        )
        self.store.cache_enabled = True
        self.addAsyncCleanup(self.store.close)
        self.request = SimpleNamespace(
            app=SimpleNamespace(state=SimpleNamespace(store=self.store))
        )
        self.requests = []
        self.sorts = []
        self.store.request = self.page

    async def page(self, path):
        url = urlsplit(path)
        pid = url.path.rsplit("/", 1)[-1]
        query = parse_qs(url.query)
        self.sorts.append(query["sort"][0])
        offset, limit = int(query["offset"][0]), int(query["limit"][0])
        self.requests.append((pid, offset, limit))
        total = 0 if pid == "2" else 505
        data = {
            "totalResults": total,
            "results": [
                {"id": n, "rating": 5, "productId": pid}
                for n in range(offset, min(total, offset + limit))
            ],
        }
        return SimpleNamespace(content=json.dumps(data).encode())

    async def test_review_cache_accounts_for_large_pages_and_refreshes(self):
        with patch("src.services.products.REVIEW_CACHE_BUDGET", 110):
            await self.store.reviews("1", 0, 100)
            await self.store.reviews("2", 0)
            self.assertEqual(self.store.review_weight, 110)
            await self.store.reviews("3", 0)
            self.assertEqual(self.store.review_weight, 20)
            self.assertEqual(len(self.store.review_cache), 2)
            key = next(iter(self.store.review_cache))
            _, value, weight = self.store.review_cache[key]
            self.store.review_cache[key] = (0, value, weight)
            await self.store.reviews("2", 0)
            self.assertEqual(self.store.review_weight, 20)
            self.assertEqual(len(self.requests), 4)
            self.assertEqual(len(self.store.cache), 0)

    async def test_disabled_cache_keeps_no_review_pages(self):
        self.store.cache_enabled = False
        await self.store.reviews("1", 0)
        await self.store.reviews("1", 0)
        self.assertFalse(self.store.review_cache)
        self.assertEqual(len(self.requests), 2)

    async def test_default_relevance_and_recent_cache_separation(self):
        await product_reviews(self.request, "1")
        await product_reviews(self.request, "1", sort="relevance")
        await product_reviews(self.request, "1", sort="recent")
        self.assertEqual(self.sorts, ["relevancy:a1", "submissiontime:desc"])

    async def test_expanded_recent_skips_embedded_preview_on_every_page(self):
        self.store.details = AsyncMock(
            return_value=(
                {"review_count": 505},
                [{"review_id": "older-featured-review"}],
            )
        )
        result = await self.store.collect("1", "expanded", 201, sort="recent")
        self.assertEqual(
            [r["review_id"] for r in result["reviews"]], list(map(str, range(201)))
        )
        self.assertEqual(result["next_offset"], 201)
        self.assertEqual(self.requests, [("1", 0, 100), ("1", 100, 100), ("1", 200, 1)])
        self.assertEqual(self.sorts, ["submissiontime:desc"] * 3)

    async def test_page_size_and_offset_are_distinct_cache_keys(self):
        default = await product_reviews(self.request, "1")
        large = await product_reviews(self.request, "1", limit=100)
        last = await product_reviews(self.request, "1", offset=500, limit=100)
        self.assertEqual(default["next_offset"], 10)
        self.assertEqual(large["next_offset"], 100)
        self.assertEqual(len(last["reviews"]), 5)
        self.assertIsNone(last["next_offset"])
        await product_reviews(self.request, "1", limit=100)
        self.assertEqual(len(self.requests), 3)

    async def test_batch_order_duplicates_and_zero_results(self):
        body = ReviewRequests(product_ids=[1, 2, 1], offset=10, limit=25)
        result = await get_product_reviews(self.request, body)
        rows = json.loads(result.body)["items"]
        self.assertEqual([i["data"]["next_offset"] for i in rows], [35, None, 35])
        self.assertEqual(rows[1]["data"]["reviews"], [])
        self.assertCountEqual(self.requests, [("1", 10, 25), ("2", 10, 25)])
        self.assertEqual(self.sorts, ["relevancy:a1"] * 2)

    async def test_expanded_counts_embedded_reviews_and_trims_last_call(self):
        self.store.details = AsyncMock(
            return_value=(
                {"review_count": 505},
                [{"review_id": str(i)} for i in range(3)],
            )
        )
        result = await self.store.collect("1", "expanded", 500)
        self.assertEqual(self.sorts, ["relevancy:a1"] * 5)
        self.assertEqual(
            [r["review_id"] for r in result["reviews"]], list(map(str, range(500)))
        )
        self.assertEqual(result["next_offset"], 500)
        self.assertIsNone(result["error"])
        self.assertEqual(
            self.requests,
            [("1", i, 100) for i in (3, 103, 203, 303)] + [("1", 403, 97)],
        )

    def test_metadata_is_only_for_requested_product(self):
        data = {
            "totalResults": 1,
            "familyGroupReviewsIncluded": True,
            "results": [
                {
                    "id": 5,
                    "productId": 2,
                    "rating": 4,
                    "isRatingsOnly": True,
                    "secondaryRatings": {"Size": {"value": 3}},
                    "color": "Blue",
                }
            ],
            "includes": {
                "products": {
                    "2": {
                        "id": "2",
                        "filteredReviewStatistics": {"averageOverallRating": 4.5},
                    }
                }
            },
        }
        result = review_page(data, "1", 0)
        self.assertIsNone(result["statistics"])
        self.assertEqual(result["reviews"][0]["product_id"], "2")
        self.assertTrue(result["reviews"][0]["ratings_only"])
        self.assertEqual(result["reviews"][0]["colour"], "Blue")
        self.assertEqual(review_page(data, "2", 0)["statistics"]["average_rating"], 4.5)

    def test_reject_invalid_page_sizes_and_oversized_responses(self):
        for limit in (0, 101):
            with self.assertRaises(ValidationError):
                ReviewRequests(product_ids=[1], limit=limit)
        with self.assertRaises(SourceError):
            review_page(
                {
                    "totalResults": 10,
                    "results": [{"id": i, "rating": 4} for i in range(2)],
                },
                "1",
                0,
                1,
            )

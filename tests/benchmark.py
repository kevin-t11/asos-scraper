"""Measure cold batches with simulated responses, without live ASOS or proxy access."""

import asyncio
import gzip
import statistics
import time
from types import SimpleNamespace

from src.routes.details import get_product_details
from src.schemas import DetailRequests
from src.services.products import ProductService
from src.sessions.rate_limit import RateLimiter, SharedClock
from tests.test_products import Storefront


class MeteredStorefront(Storefront):
    def __init__(self, timed):
        super().__init__()
        self.body_bytes = 0
        self.limiter = RateLimiter(SharedClock(20, shared=False)) if timed else None

    async def get(self, url, **kwargs):
        if self.limiter:
            await self.limiter.start()
            await asyncio.sleep(0.1)
        response = await super().get(url, **kwargs)
        self.body_bytes += len(gzip.compress(response.content, compresslevel=4))
        return response


async def measure(view, *, timed):
    upstream = MeteredStorefront(timed)
    store = ProductService(upstream)
    store.cache_enabled = False
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(store=store)))
    count = 100 if timed else 1000
    body = DetailRequests(
        product_ids=list(range(100000000, 100000000 + count)), view=view
    )
    try:
        start = time.perf_counter()
        result = await get_product_details(request, body)
        elapsed = time.perf_counter() - start
        if result.status_code != 200:
            raise RuntimeError(f"Batch failed with HTTP {result.status_code}")
        if not timed:
            output_bytes = len(gzip.compress(result.body, compresslevel=4))
            print(
                f"{view} ({count} IDs): {len(upstream.calls)} starts, "
                f"{upstream.peak} peak concurrent, {upstream.body_bytes} upstream bytes, "
                f"{output_bytes} client bytes"
            )
        return elapsed
    finally:
        await store.close()


async def main():
    for view in ("compact", "stock"):
        await measure(view, timed=False)
        durations = [await measure(view, timed=True) for _ in range(3)]
        print(
            f"{view} (100 IDs, 100 ms per request, 20 RPS): "
            f"median {statistics.median(durations):.3f} s"
        )


if __name__ == "__main__":
    asyncio.run(main())

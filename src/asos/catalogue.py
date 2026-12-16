"""UK storefront catalogue projections. Fetch only the fields requested."""

import asyncio
import json
import time
from collections import OrderedDict

from src.config import BATCH_SIZE
from src.errors import SourceError

PREFIX = "/api/product/catalogue/v4/"


def index_rows(response, field):
    """Index a catalogue list by its product ID field."""
    rows = json.loads(response.content)
    if not isinstance(rows, list):
        raise SourceError("Unexpected catalogue format")
    return {str(row[field]): row for row in rows}


class CatalogueRows:
    """Per-product cache and in-flight sharing within a single UK worker."""

    def __init__(self, store):
        self.store = store
        self.cache = OrderedDict()
        self.pending = {}
        self.queues = {"summary": {}, "stock": {}}
        self.tasks = set()

    async def read(self, kind, ids):
        """Share overlapping lookups and return only rows the catalogue supplied."""
        now = time.monotonic()
        rows = {}
        waiting = {}
        for pid in dict.fromkeys(ids):
            key = (kind, pid)
            hit = self.cache.get(key) if self.store.cache_enabled else None
            if hit and hit[0] > now:
                self.cache.move_to_end(key)
                self.store.stats["catalogue_hits"] += 1
                rows[pid] = hit[1]
                continue
            if key in self.pending:
                self.store.stats["catalogue_shared"] += 1
            else:
                f = asyncio.get_running_loop().create_future()
                self.pending[key] = f
                queue = self.queues[kind]
                if not queue:
                    task = asyncio.create_task(self.dispatch(kind))
                    self.tasks.add(task)
                    task.add_done_callback(self.tasks.discard)
                queue[pid] = f
            waiting[pid] = self.pending[key]
        if waiting:
            results = await asyncio.gather(
                *(asyncio.shield(f) for f in waiting.values())
            )
            for pid, result in zip(waiting, results):
                if isinstance(result, Exception):
                    raise result
                rows[pid] = result
        return {pid: r for pid, r in rows.items() if r is not None}

    async def dispatch(self, kind):
        """Combine requests arriving within two milliseconds into batches of up to 100."""
        queue = self.queues[kind]
        try:
            await asyncio.sleep(0.002)
            self.queues[kind] = {}
            ids = list(queue)
            for i in range(0, len(ids), BATCH_SIZE):
                await self.fetch_rows(kind, ids[i : i + BATCH_SIZE])
        finally:
            if self.queues[kind] is queue:
                self.queues[kind] = {}
            for pid, f in queue.items():
                if not f.done():
                    self.pending.pop((kind, pid), None)
                    f.cancel()

    async def fetch_rows(self, kind, ids):
        """Settle every waiting ID, including missing rows and upstream failures."""
        joined = ",".join(sorted(ids))
        if kind == "summary":
            path = (
                f"{PREFIX}summaries?productIds={joined}&store=COM&lang=en-GB&country=GB"
            )
            field, ttl = "id", 60
        else:
            path = f"{PREFIX}stockprice?productIds={joined}&store=COM&currency=GBP&country=GB"
            field, ttl = "productId", 30
        try:
            rows = await self.store.get(path, lambda r: index_rows(r, field), 0)
        except SourceError as exc:
            for pid in ids:
                self.pending.pop((kind, pid)).set_result(exc)
            return

        now = time.monotonic()
        for pid in ids:
            key = (kind, pid)
            row = rows.get(pid)
            if self.store.cache_enabled:
                self.cache[key] = (now + (ttl if row is not None else 3), row)
                self.cache.move_to_end(key)
                if len(self.cache) > 2048:
                    self.cache.popitem(last=False)
            self.pending.pop(key).set_result(row)


async def fetch_batch(store, ids, need_stock):
    """Resolve product URLs, optionally fetching inventory for matched IDs."""
    cards = await store.catalogue.read("summary", ids)
    for pid, row in cards.items():
        if isinstance(row.get("pdpUrl"), str):
            store.remember(pid, row["pdpUrl"])
    stock = await store.catalogue.read("stock", cards) if need_stock and cards else {}
    return cards, stock


def compact_product(pid, card, stock):
    """Require matching catalogue and inventory records with a GBP price."""
    if not card or str(card.get("id")) != pid or not card.get("name"):
        raise SourceError("Product absent from summary", 404)
    images = []
    for image in card.get("images") or []:
        src = image.get("url")
        if src:
            images.append(
                {
                    "url": src
                    if src.startswith("https://")
                    else "https://" + src.lstrip("/"),
                    "colour": image.get("colour"),
                    "is_primary": image.get("isPrimary"),
                }
            )
    data = {
        "product_id": pid,
        "product_code": str(card["productCode"])
        if card.get("productCode") is not None
        else None,
        "name": card["name"],
        "brand": card.get("brandName"),
        "brand_id": card.get("brandId"),
        "url": card.get("pdpUrl"),
        "images": images,
        "colour": card.get("colour")
        or next((x["colour"] for x in images if x["is_primary"]), None),
    }
    if not stock or str(stock.get("productId")) != pid:
        raise SourceError("No matching inventory for this product")
    price = stock.get("productPrice") or {}
    current = (price.get("current") or {}).get("value")
    if (
        current is None
        or price.get("currency") != "GBP"
        or not isinstance(stock.get("isInStock"), bool)
    ):
        raise SourceError("Incomplete UK price or stock")
    data.update(
        price=current,
        previous_price=(price.get("previous") or {}).get("value"),
        discount_percentage=price.get("discountPercentage"),
        currency=price["currency"],
        in_stock=stock["isInStock"],
        variants=[
            {
                "variant_id": str(v["id"]),
                "in_stock": v.get("isInStock"),
                "low_stock": v.get("isLowInStock"),
                "restocking": v.get("isRestockingSoon"),
                "price": ((v.get("price") or {}).get("current") or {}).get("value"),
            }
            for v in stock.get("variants") or []
            if v.get("id") is not None
        ],
    )
    return data

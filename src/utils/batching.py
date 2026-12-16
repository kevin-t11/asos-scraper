"""Bound pending work independently of the size of the input array."""

import asyncio

from fastapi.responses import JSONResponse

from src.config import BATCH_SIZE
from src.errors import SourceError

PIPELINE_DEPTH = 3
BATCH_RESPONSES = {
    207: {"description": "Partial success. Inspect items[].ok and any errors."}
}


async def fetch_item(value, field, lookup):
    """Keep item errors local so other products can finish."""
    try:
        data = await lookup(value)
        return {field: value, "ok": not data.get("error"), "data": data}
    except SourceError as exc:
        return {field: value, "ok": False, "status": exc.status, "error": exc.message}


async def fetch_full(groups, field, prepare, results):
    """Resolve URLs in parallel, freeing one slot as each page finishes."""
    capacity = asyncio.Semaphore(PIPELINE_DEPTH * BATCH_SIZE)

    async def page(value, lookup):
        try:
            results[value] = await fetch_item(value, field, lookup)
        finally:
            capacity.release()

    async def produce(tasks):
        for group in groups:
            lookup = await prepare(group)
            for value in group:
                await capacity.acquire()
                tasks.create_task(page(value, lookup))

    async with asyncio.TaskGroup() as tasks:
        for _ in range(PIPELINE_DEPTH):
            tasks.create_task(produce(tasks))


async def run_many(values, field, mode, fetch=None, *, prepare=None):
    """Fetch each distinct input once and return one result per original position."""
    distinct = list(dict.fromkeys(values))
    groups = (distinct[i : i + BATCH_SIZE] for i in range(0, len(distinct), BATCH_SIZE))
    results = {}
    if prepare:
        await fetch_full(groups, field, prepare, results)
    else:
        for group in groups:
            rows = await asyncio.gather(
                *(fetch_item(value, field, fetch) for value in group)
            )
            results.update(zip(group, rows, strict=True))

    items = [results[value] for value in values]
    ok = sum(item["ok"] for item in items)
    return JSONResponse(
        {"mode": mode, "succeeded": ok, "failed": len(items) - ok, "items": items},
        status_code=200 if ok == len(items) else 207 if ok else 502,
    )

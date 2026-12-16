"""Fetch full or compact product details."""

from fastapi import APIRouter, Request

from src.schemas import PID, DetailRequests
from src.utils.batching import BATCH_RESPONSES, run_many

router = APIRouter()


@router.post("/details", responses=BATCH_RESPONSES)
async def get_product_details(request: Request, body: DetailRequests):
    """Look up IDs in order. Full includes page attributes and sizes. Compact uses catalogue and stock data only."""
    store = request.app.state.store
    if body.view == "compact":
        lookup = await store.prepare_compact(body.product_ids)
        return await run_many(body.product_ids, "product_id", "compact", lookup)
    return await run_many(
        body.product_ids, "product_id", "details", prepare=store.prepare_full
    )


@router.get("/{product_id}/details")
async def product_details(request: Request, product_id: PID):
    """Return full product information, including variants and ratings."""
    return await request.app.state.store.collect(product_id, "details", 0)

"""Fetch full or compact product details."""

from functools import partial

from fastapi import APIRouter, Request

from src.schemas import PID, DetailRequests
from src.utils.batching import BATCH_RESPONSES, run_many

router = APIRouter()


@router.post("/details", responses=BATCH_RESPONSES)
async def get_product_details(request: Request, body: DetailRequests):
    """Look up IDs in order. Choose full details, compact catalogue data or price and inventory only."""
    store = request.app.state.store
    if body.view in ("compact", "stock"):
        return await run_many(
            body.product_ids,
            "product_id",
            body.view,
            prepare=partial(store.prepare_compact, stock_only=body.view == "stock"),
        )
    return await run_many(
        body.product_ids, "product_id", "details", prepare=store.prepare_full
    )


@router.get("/{product_id}/details")
async def product_details(request: Request, product_id: PID):
    """Return full product information, including variants and ratings."""
    return await request.app.state.store.collect(product_id, "details", 0)

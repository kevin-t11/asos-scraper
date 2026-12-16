"""Fetch review pages by product ID and offset."""

from fastapi import APIRouter, Query, Request

from src.schemas import PID, ReviewRequests
from src.utils.batching import BATCH_RESPONSES, run_many

router = APIRouter()


@router.post("/reviews", responses=BATCH_RESPONSES)
async def get_product_reviews(request: Request, body: ReviewRequests):
    """Return one review page per product. Follow each next_offset separately."""
    store = request.app.state.store
    return await run_many(
        body.product_ids,
        "product_id",
        "reviews",
        lambda pid: store.reviews(pid, body.offset),
    )


@router.get("/{product_id}/reviews")
async def product_reviews(
    request: Request, product_id: PID, offset: int = Query(0, ge=0, le=100000)
):
    """Read up to ten reviews starting at offset. A null next_offset means the last page."""
    return await request.app.state.store.reviews(product_id, offset)

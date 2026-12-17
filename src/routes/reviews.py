"""Fetch review pages by product ID and offset."""

from typing import Annotated

from fastapi import APIRouter, Query, Request

from src.schemas import (
    DEFAULT_REVIEW_SORT,
    MAX_REVIEW_PAGE,
    PID,
    ReviewRequests,
    ReviewSort,
)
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
        lambda pid: store.reviews(pid, body.offset, body.limit, sort=body.sort),
    )


@router.get("/{product_id}/reviews")
async def product_reviews(
    request: Request,
    product_id: PID,
    offset: Annotated[int, Query(ge=0, le=100000)] = 0,
    limit: Annotated[int, Query(ge=1, le=MAX_REVIEW_PAGE)] = 10,
    sort: ReviewSort = DEFAULT_REVIEW_SORT,
):
    """Read one page starting at offset. Defaults to ten reviews in ASOS relevance order. A null next_offset means the last page."""
    return await request.app.state.store.reviews(product_id, offset, limit, sort=sort)

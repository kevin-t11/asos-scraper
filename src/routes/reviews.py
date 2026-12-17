"""Fetch review pages by product ID and offset."""

from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from src.schemas import (
    DEFAULT_REVIEW_LIMIT,
    DEFAULT_REVIEW_SORT,
    PID,
    ReviewLimit,
    ReviewRequests,
    ReviewSort,
)
from src.utils.batching import BATCH_RESPONSES, run_many

router = APIRouter()


@router.post("/reviews", responses=BATCH_RESPONSES)
async def get_product_reviews(request: Request, body: ReviewRequests):
    """Return a review count or all remaining reviews per product."""
    store = request.app.state.store
    return await run_many(
        body.product_ids,
        "product_id",
        "reviews",
        lambda pid: store.reviews(pid, body.offset, body.max_reviews, sort=body.sort),
    )


@router.get(
    "/{product_id}/reviews", responses={207: {"description": "Partial reviews"}}
)
async def product_reviews(
    request: Request,
    product_id: PID,
    offset: Annotated[int, Query(ge=0)] = 0,
    max_reviews: ReviewLimit = DEFAULT_REVIEW_LIMIT,
    sort: ReviewSort = DEFAULT_REVIEW_SORT,
    limit: Annotated[ReviewLimit | None, Query(deprecated=True)] = None,
):
    """Return reviews from offset in ASOS relevance order by default. Use max_reviews=all for the remaining reviews."""
    if limit is not None:
        if "max_reviews" in request.query_params:
            raise HTTPException(422, "Provide only one of max_reviews and limit")
        max_reviews = limit
    data = await request.app.state.store.reviews(
        product_id, offset, max_reviews, sort=sort
    )
    if data.get("error"):
        return JSONResponse(data, status_code=207)
    return data

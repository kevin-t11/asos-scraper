"""Combine full product details and reviews."""

from typing import Annotated

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse

from src.schemas import (
    DEFAULT_EXPANDED_REVIEWS,
    DEFAULT_REVIEW_SORT,
    MAX_REVIEWS,
    PID,
    ExpandedRequests,
    ReviewSort,
)
from src.utils.batching import BATCH_RESPONSES, run_many

router = APIRouter()


@router.post("/expanded", responses=BATCH_RESPONSES)
async def get_expanded_products(request: Request, body: ExpandedRequests):
    """Return details plus up to max_reviews reviews per product."""
    store = request.app.state.store
    paths = await store.resolve_paths(body.product_ids)
    return await run_many(
        body.product_ids,
        "product_id",
        "expanded",
        lambda pid: store.collect(
            pid, "expanded", body.max_reviews, resolved=paths.get(pid), sort=body.sort
        ),
    )


@router.get(
    "/{product_id}/expanded", responses={207: {"description": "Partial reviews"}}
)
async def expanded_product(
    request: Request,
    product_id: PID,
    max_reviews: Annotated[int, Query(ge=1, le=MAX_REVIEWS)] = DEFAULT_EXPANDED_REVIEWS,
    sort: ReviewSort = DEFAULT_REVIEW_SORT,
):
    """Include reviews with full details. A failed review request retains the details and returns HTTP 207."""
    data = await request.app.state.store.collect(
        product_id, "expanded", max_reviews, sort=sort
    )
    return JSONResponse(data, status_code=207 if data["error"] else 200)

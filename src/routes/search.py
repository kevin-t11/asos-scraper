"""Search one or more keywords."""

from typing import Annotated

from fastapi import APIRouter, Query, Request

from src.schemas import Searches
from src.utils.batching import BATCH_RESPONSES, run_many

router = APIRouter()


@router.get("/search")
async def search_products(
    request: Request,
    q: Annotated[str, Query(min_length=1, max_length=150, pattern=r"\S")],
    page: int = Query(1, ge=1, le=1000),
):
    """Search one keyword and return a page of product cards."""
    return await request.app.state.store.find(q.strip(), page)


@router.post("/search", responses=BATCH_RESPONSES)
async def search_keywords(request: Request, body: Searches):
    """Return one page of product cards per keyword in input order."""
    store = request.app.state.store
    return await run_many(
        body.keywords, "keyword", "search", lambda q: store.find(q, body.page)
    )

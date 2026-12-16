"""FastAPI entry point for UK product search, details and reviews."""

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal

from dotenv import load_dotenv
from fastapi import APIRouter, FastAPI, Query
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StringConstraints, field_validator

from batching import run_many
from client import AsosClient
from parsers import SourceError
from transport import open_transport

PID = Annotated[str, StringConstraints(pattern=r"^[0-9]{1,12}$")]
Keyword = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=150)
]
MAX_REVIEWS = 500


class Searches(BaseModel, extra="forbid"):
    keywords: list[Keyword] = Field(
        min_length=1, max_length=20, examples=[["white tshirt", "blue jeans"]]
    )
    page: int = Field(default=1, ge=1, le=1000)


class Products(BaseModel, extra="forbid"):
    product_ids: list[PID] = Field(
        min_length=1, max_length=20, examples=[["204887432", "204813618"]]
    )

    @field_validator("product_ids", mode="before")
    @classmethod
    def ids(cls, ids):
        """Accept integer IDs without treating booleans as numbers."""
        if isinstance(ids, list):
            return [str(i) if type(i) is int else i for i in ids]
        return ids


class DetailRequests(Products):
    product_ids: list[PID] = Field(
        min_length=1,
        examples=[["211638467", "204887432"]],
        description="One or more UK product IDs. Duplicates keep their input positions.",
    )
    country: Literal["GB"] = "GB"
    currency: Literal["GBP"] = "GBP"
    view: Literal["full", "compact"] = Field(
        default="full",
        description="Full page fields or compact with price and inventory.",
    )


class ReviewRequests(Products):
    offset: int = Field(default=0, ge=0, le=100000)


class ExpandedRequests(Products):
    max_reviews: int = Field(
        default=MAX_REVIEWS,
        ge=1,
        le=MAX_REVIEWS,
        description="Maximum reviews per product",
    )


class Bulk(Products):
    product_ids: list[PID] = Field(min_length=2, max_length=20)
    mode: Literal["details", "reviews", "expanded", "enriched"] = "details"
    max_reviews: int = Field(default=10, ge=1, le=MAX_REVIEWS)


@asynccontextmanager
async def lifespan(app):
    """Share connections and a single upstream rate limit across all routes."""
    load_dotenv(Path(__file__).with_name(".env"), override=False, interpolate=False)
    async with open_transport() as transport:
        app.state.store = AsosClient(transport)
        try:
            yield
        finally:
            await app.state.store.close()


app = FastAPI(
    title="ASOS UK Products",
    version="1.8.0",
    description="UK storefront • GBP. POST accepts arrays and preserves input order. Check each item when the response status is 207.",
    lifespan=lifespan,
)
app.add_middleware(GZipMiddleware, minimum_size=1024, compresslevel=4)
ROOT = "/asos/v1/product"
products = APIRouter(
    responses={
        502: {"description": "Invalid upstream response or all batch items failed"},
        503: {"description": "Upstream unavailable or access paused"},
        504: {"description": "Upstream timeout or connection failure"},
    }
)
BATCH = {207: {"description": "Partial success. Inspect items[].ok and any errors."}}


@app.exception_handler(SourceError)
async def source_failure(request, exc):
    """Expose a stable error message without upstream bodies or credentials."""
    return JSONResponse({"error": exc.message}, status_code=exc.status)


@products.get("/search")
async def search_products(
    q: Annotated[str, Query(min_length=1, max_length=150, pattern=r"\S")],
    page: int = Query(1, ge=1, le=1000),
):
    """Search one keyword and return a page of product cards."""
    return await app.state.store.find(q.strip(), page)


@products.post("/search", responses=BATCH)
async def search_keywords(body: Searches):
    """Return one page of product cards per keyword in input order."""
    return await run_many(
        body.keywords, "keyword", "search", lambda q: app.state.store.find(q, body.page)
    )


@products.post("/details", responses=BATCH)
async def get_product_details(body: DetailRequests):
    """Look up IDs in order. Full includes page attributes and sizes. Compact uses catalogue and stock data only."""
    store = app.state.store
    if body.view == "compact":
        lookup = await store.prepare_compact(body.product_ids)
        return await run_many(body.product_ids, "product_id", "compact", lookup)
    return await run_many(
        body.product_ids, "product_id", "details", prepare=store.prepare_full
    )


@products.post("/reviews", responses=BATCH)
async def get_product_reviews(body: ReviewRequests):
    """Return one review page per product. Follow each next_offset separately."""
    return await run_many(
        body.product_ids,
        "product_id",
        "reviews",
        lambda pid: app.state.store.reviews(pid, body.offset),
    )


@products.post("/expanded", responses=BATCH)
async def get_expanded_products(body: ExpandedRequests):
    """Return details plus up to max_reviews reviews per product."""
    return await run_many(
        body.product_ids,
        "product_id",
        "expanded",
        lambda pid: app.state.store.collect(pid, "expanded", body.max_reviews),
    )


@products.post("/bulk", include_in_schema=False)
async def bulk_products(body: Bulk):
    """Support the older mixed-mode batch request."""
    mode = "expanded" if body.mode == "enriched" else body.mode
    return await run_many(
        body.product_ids,
        "product_id",
        body.mode,
        lambda pid: app.state.store.collect(pid, mode, body.max_reviews),
    )


@products.get("/{product_id}/details")
async def product_details(product_id: PID):
    """Return full product information, including variants and ratings."""
    return await app.state.store.collect(product_id, "details", 0)


@products.get("/{product_id}/reviews")
async def product_reviews(product_id: PID, offset: int = Query(0, ge=0, le=100000)):
    """Read up to ten reviews starting at offset. A null next_offset means the last page."""
    return await app.state.store.reviews(product_id, offset)


@products.get("/{product_id}/enriched", include_in_schema=False)
@products.get(
    "/{product_id}/expanded", responses={207: {"description": "Partial reviews"}}
)
async def expanded_product(
    product_id: PID, max_reviews: int = Query(MAX_REVIEWS, ge=1, le=MAX_REVIEWS)
):
    """Include reviews with full details. A failed later page returns partial data and HTTP 207."""
    data = await app.state.store.collect(product_id, "expanded", max_reviews)
    return JSONResponse(data, status_code=207 if data["error"] else 200)


app.include_router(products, prefix=ROOT)
app.include_router(products, prefix="/v1/asos/products", include_in_schema=False)

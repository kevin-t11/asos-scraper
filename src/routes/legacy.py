"""Compatibility routes for the original bulk and enriched endpoints."""

from fastapi import APIRouter, Request

from src.routes.expanded import expanded_product
from src.schemas import Bulk
from src.utils.batching import run_many

LEGACY_ROOT = "/v1/asos/products"

router = APIRouter(include_in_schema=False)
router.add_api_route("/{product_id}/enriched", expanded_product, methods=["GET"])


@router.post("/bulk")
async def bulk_products(request: Request, body: Bulk):
    """Support the older mixed-mode batch request."""
    mode = "expanded" if body.mode == "enriched" else body.mode
    store = request.app.state.store
    paths = await store.resolve_paths(body.product_ids) if mode != "reviews" else {}
    return await run_many(
        body.product_ids,
        "product_id",
        body.mode,
        lambda pid: store.collect(
            pid, mode, body.max_reviews, resolved=paths.get(pid), sort=body.sort
        ),
    )

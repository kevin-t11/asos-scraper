"""Register the product endpoints in one place."""

from fastapi import APIRouter

from src.routes import details, expanded, legacy, reviews, search

ROOT = "/asos/v1/product"
products = APIRouter(
    responses={
        502: {"description": "Invalid upstream response or all batch items failed"},
        503: {"description": "Upstream unavailable or access paused"},
        504: {"description": "Upstream timeout or connection failure"},
    }
)


products.include_router(search.router)
products.include_router(details.router)
products.include_router(reviews.router)
products.include_router(expanded.router)
products.include_router(legacy.router)

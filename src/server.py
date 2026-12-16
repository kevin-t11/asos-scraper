"""FastAPI configuration, shared application resources and error handling."""

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse

from src.asos.transport import open_transport
from src.config import load_environment
from src.errors import SourceError
from src.routes import ROOT, products
from src.routes.legacy import LEGACY_ROOT
from src.services.products import ProductService


@asynccontextmanager
async def lifespan(app):
    """Share connections and a single upstream rate limit across all routes."""
    load_environment()
    async with open_transport() as transport:
        app.state.store = ProductService(transport)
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


@app.exception_handler(SourceError)
async def source_failure(request, exc):
    """Expose a stable error message without upstream bodies or credentials."""
    return JSONResponse({"error": exc.message}, status_code=exc.status)


app.include_router(products, prefix=ROOT)
app.include_router(products, prefix=LEGACY_ROOT, include_in_schema=False)

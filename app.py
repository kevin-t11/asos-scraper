"""Uvicorn entry point. Run with `python -m uvicorn app:app --workers 4`."""

from src.server import app

__all__ = ["app"]

"""Project paths and storefront configuration shared by all workers."""

import os
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
RATE_LIMIT_DB = PROJECT_ROOT / ".asos-rate.sqlite3"
BASE = "https://www.asos.com"
BATCH_SIZE = 100
COMPACT_BATCH_SIZE = 10


def load_environment():
    """Load local settings at startup, preserving explicit environment variables."""
    load_dotenv(PROJECT_ROOT / ".env", override=False, interpolate=False)


def webshare_url(name):
    """Read a fixed proxy URL from the environment without logging credentials."""
    value = os.getenv(name)
    if not value:
        return None
    parsed = urlsplit(value)
    if (
        parsed.hostname != "p.webshare.io"
        or parsed.scheme not in {"https", "http"}
        or "{slot}" in value
    ):
        raise ValueError(f"{name} must be a fixed Webshare proxy URL")
    return value

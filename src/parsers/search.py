"""Read search cards and pagination from embedded page data."""

import json
import re
from urllib.parse import urljoin

from src.config import BASE
from src.errors import SourceError


def search(html, page):
    """Extract product cards and pagination from embedded search JSON."""
    marker = "asos.plp._data=JSON.parse('"
    if marker not in html:
        raise SourceError("Search state missing")
    raw = html.split(marker, 1)[1].split("');", 1)[0]
    # Only decode the outer JavaScript string. Never eval storefront code.
    raw = re.sub(r"\\(['\\])", lambda m: m[1], raw)
    data = json.loads(raw)["search"]
    if data.get("error") or data.get("redirectUrl"):
        raise SourceError("Search error or redirect")
    items = []
    for item in data["products"]:
        if not item.get("id") or not item.get("url"):
            continue
        product_id = str(item["id"])
        path = urljoin(BASE + "/", item["url"]).split("#")[0]
        items.append(
            {
                "product_id": product_id,
                "product_code": str(item.get("productCode") or ""),
                "name": item["description"],
                "brand": item.get("brandName"),
                "colour": item.get("colour"),
                "url": path,
                "price": item["price"]
                if item.get("reducedPrice") is None
                else item["reducedPrice"],
                "original_price": item["price"],
                "currency": "GBP",
                "image": re.sub(r"^(?:https?:)?/*", "https://", item.get("image") or "")
                if item.get("image")
                else None,
            }
        )
    if data["itemCount"] and not items:
        raise SourceError("No parseable search cards")
    return {
        "query": data["searchTerm"],
        "page": page,
        "total": data["itemCount"],
        "page_size": data["pageSize"],
        "products": items,
    }

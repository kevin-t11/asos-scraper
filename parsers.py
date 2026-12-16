"""Read public UK storefront state without executing page JavaScript."""

import json
import re
from urllib.parse import parse_qs, urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser

BASE = "https://www.asos.com"
DECODER = json.JSONDecoder()


class SourceError(Exception):
    """Safe upstream error and HTTP status for a single lookup."""

    def __init__(self, message, status=502):
        self.message = message
        self.status = status
        super().__init__(message)


def state(html, key, default=None):
    """Decode the last assignment for a field, skipping earlier placeholders."""
    marker = "window.asos.pdp.config." + key + " = "
    pos = html.rfind(marker)
    if pos < 0:
        return default
    start = pos + len(marker)
    if html[start : start + 1] == "'":
        # Decode the surrounding JavaScript string before parsing its JSON.
        start += 1
        end = html.find("';", start)
        if end >= 0:
            raw = html[start:end]
            if "\\" in raw:
                raw = re.sub(r"\\(['\\])", lambda m: m[1], raw)
            return json.loads(raw)
    return DECODER.raw_decode(html, start)[0]


def plain(value):
    """Extract plain text from an optional HTML fragment."""
    if not value:
        return None
    return LexborHTMLParser(value).body.text(separator=" ", strip=True)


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


def review(item, pid):
    """Normalize a review from the page or the reviews endpoint."""
    return {
        "review_id": str(item["id"]),
        "product_id": str(item.get("productId") or pid),
        "rating": item["rating"],
        "title": item.get("title"),
        "text": item.get("reviewText"),
        "locale": item.get("contentLocale"),
        "recency": item.get("submissionRecency"),
        "photos": item.get("photos", []),
        "badges": item.get("badges"),
        "submitted_at": item.get("submissionTime"),
        "recommended": item.get("isRecommended"),
    }


def review_page(data, pid, offset):
    """Verify the result count and product ownership before computing the next offset."""
    total = data["totalResults"]
    items = [review(r, pid) for r in data["results"]]
    if not isinstance(total, int) or total < 0 or (not items and offset < total):
        raise SourceError("Inconsistent reviews response")
    if not data.get("familyGroupReviewsIncluded") and any(
        r["product_id"] != pid for r in items
    ):
        raise SourceError("Wrong review product")
    return {
        "product_id": pid,
        "offset": offset,
        "total": total,
        "reviews": items,
        "family_reviews": bool(data.get("familyGroupReviewsIncluded")),
        "summary": data.get("reviewsSummary"),
        "next_offset": offset + len(items) if offset + len(items) < total else None,
    }


class MissingPrice(SourceError):
    def __init__(self):
        super().__init__("Missing product price")


def stock_path(html, pid):
    """Build the fixed UK stock path from a matching product ID and validated version."""
    m = re.search(
        r"stockPriceApiUrl = '(/api/product/catalogue/v4/stockprice[?][^']+)'", html
    )
    if not m:
        return None

    params = parse_qs(urlsplit(m[1]).query)
    version = params.get("keyStoreDataversion", [""])[0]
    if pid not in params.get("productIds", [""])[0].split(",") or not re.fullmatch(
        r"[a-zA-Z0-9_-]{1,80}", version
    ):
        return None
    return f"/api/product/catalogue/v4/stockprice?productIds={pid}&store=COM&currency=GBP&keyStoreDataversion={version}&country=GB"


def product(html, pid, url, stock_rows=None):
    """Join page attributes and stock by variant ID. Return details and embedded reviews."""
    p = state(html, "product")
    if not p or str(p["id"]) != pid or not p.get("name"):
        raise SourceError("Missing or mismatched product")
    if stock_rows is None:
        try:
            stock_rows = state(html, "stockPriceResponse", []) or []
        except json.JSONDecodeError as exc:
            raise MissingPrice() from exc
    stock = next(
        (row for row in stock_rows if str(row["productId"]) == pid),
        None,
    )
    if (
        not stock
        or ((stock.get("productPrice") or {}).get("current") or {}).get("value") is None
    ):
        raise MissingPrice()
    price = stock["productPrice"]
    if price.get("currency") != "GBP" or not isinstance(stock.get("isInStock"), bool):
        raise SourceError("Incomplete UK price or stock")
    inventory = {v["id"]: v for v in stock["variants"]}
    variants = []
    for v in p["variants"]:
        inv = inventory.get(v["variantId"], {})
        variants.append(
            {
                "variant_id": str(v["variantId"]),
                "sku": v.get("sku"),
                "size": v.get("size"),
                "colour": v.get("colour"),
                "colour_way_id": v.get("colourWayId"),
                "in_stock": inv.get("isInStock"),
                "low_stock": inv.get("isLowInStock"),
                "restocking": inv.get("isRestockingSoon"),
                "price": inv.get("price"),
            }
        )
    ratings = state(html, "ratings") or {}
    desc = state(html, "productDescription") or {}
    details = {
        "product_id": pid,
        "product_code": str(p["productCode"]),
        "url": url,
        "name": p["name"],
        "brand": p.get("brandName"),
        "brand_id": p.get("brandId"),
        "product_type": p.get("productType"),
        "gender": p.get("gender"),
        "fit": p.get("fitType"),
        "country_of_manufacture": p.get("countryOfManufacture"),
        "description": plain(desc.get("productDescription") or p.get("description")),
        "brand_description": plain(desc.get("brandDescription")),
        "size_and_fit": plain(desc.get("sizeAndFit")),
        "care": plain(desc.get("careInfo")),
        "materials": plain(desc.get("aboutMe")),
        "size_guide": p.get("sizeGuide"),
        "images": p.get("images"),
        "media": p.get("media"),
        "categories": state(html, "breadcrumbsData"),
        "price": price["current"]["value"],
        "currency": price["currency"],
        "previous_price": (price.get("previous") or {}).get("value"),
        "discount_percentage": price.get("discountPercentage"),
        "in_stock": stock["isInStock"],
        "variants": variants,
        "average_rating": ratings.get("averageOverallRating"),
        "review_count": ratings.get("totalReviewCount"),
        "rating_distribution": ratings.get("ratingDistribution"),
        "sub_ratings": ratings.get("subRatings"),
        "review_summary": ratings.get("reviewsSummary"),
    }
    return details, [review(r, pid) for r in ratings.get("reviews") or []]

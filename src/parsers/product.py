"""Read public UK storefront state without executing page JavaScript."""

import json
import re
from urllib.parse import parse_qs, urlsplit

from selectolax.lexbor import LexborHTMLParser

from src.errors import MissingPrice, SourceError
from src.parsers.reviews import review

DECODER = json.JSONDecoder()
FIELDS = (
    "product",
    "stockPriceResponse",
    "ratings",
    "breadcrumbsData",
    "productDescription",
)
ASSIGNMENT = re.compile(
    r"window\.asos\.pdp\.config\.(" + "|".join(FIELDS) + r")\s*=\s*"
)


def decode_state(html, start):
    """Decode an assignment without executing page scripts."""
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


def datasets(html):
    """Read the last assignment of each field, skipping earlier placeholders."""
    starts = {m[1]: m.end() for m in ASSIGNMENT.finditer(html)}
    values = {}
    for key, start in starts.items():
        try:
            values[key] = decode_state(html, start)
        except json.JSONDecodeError:
            if key != "stockPriceResponse":
                raise
            # Preserve the versioned inventory fallback on malformed stock.
    return values


def matching_stock(rows, pid):
    """Find the requested product even when the page contains related products."""
    if isinstance(rows, list):
        return next(
            (
                row
                for row in rows
                if isinstance(row, dict) and str(row.get("productId")) == pid
            ),
            None,
        )
    return None


def plain(value):
    """Extract plain text from an optional HTML fragment."""
    if not value:
        return None
    return LexborHTMLParser(value).body.text(separator=" ", strip=True)


def stock_path(html, pid):
    """Build the fixed UK stock path from a matching product ID and validated version."""
    m = re.search(
        r"stockPriceApiUrl\s*=\s*'(/api/product/catalogue/v4/stockprice[?][^']+)'", html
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


def product(values, pid, url, stock_rows=None):
    """Join page attributes and stock by variant ID. Return details and embedded reviews."""
    if isinstance(values, str):
        values = datasets(values)
    p = values.get("product")
    if not p or str(p["id"]) != pid or not p.get("name"):
        raise SourceError("Missing or mismatched product")
    if stock_rows is None:
        stock_rows = values.get("stockPriceResponse")
    stock = matching_stock(stock_rows, pid)
    if (
        not stock
        or ((stock.get("productPrice") or {}).get("current") or {}).get("value") is None
    ):
        raise MissingPrice()
    price = stock["productPrice"]
    if price.get("currency") != "GBP" or not isinstance(stock.get("isInStock"), bool):
        raise SourceError("Incomplete UK price or stock")
    inventory = {str(v["id"]): v for v in stock["variants"]}
    variants = []
    for v in p["variants"]:
        inv = inventory.get(str(v["variantId"]), {})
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
    ratings = values.get("ratings") or {}
    desc = values.get("productDescription") or {}
    count = ratings.get("totalReviewCount")
    if type(count) is not int or count < 0:
        count = None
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
        "categories": values.get("breadcrumbsData"),
        "price": price["current"]["value"],
        "currency": price["currency"],
        "previous_price": (price.get("previous") or {}).get("value"),
        "discount_percentage": price.get("discountPercentage"),
        "in_stock": stock["isInStock"],
        "variants": variants,
        "average_rating": ratings.get("averageOverallRating"),
        "review_count": count,
        "rating_distribution": ratings.get("ratingDistribution"),
        "sub_ratings": ratings.get("subRatings"),
        "review_summary": ratings.get("reviewsSummary"),
    }
    # A listed size can be absent from both embedded and catalogue inventory.
    # Preserve its SKU and size, and distinguish unknown stock from sold out.
    missing = [v["variant_id"] for v in variants if v["in_stock"] is None]
    if missing:
        details["missing_inventory_variant_ids"] = missing
    return details, [review(r, pid) for r in ratings.get("reviews") or []]

"""Normalize customer reviews and validate review pages."""

from src.errors import SourceError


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
    if (
        type(total) is not int
        or total < 0
        or data.get("offset", offset) != offset
        or len(items) > min(10, max(0, total - offset))
        or (not items and offset < total)
    ):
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

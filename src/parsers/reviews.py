"""Normalize customer reviews and validate review pages."""

from src.errors import SourceError
from src.schemas import DEFAULT_REVIEW_LIMIT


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
        "ratings_only": item.get("isRatingsOnly"),
        "rating_range": item.get("ratingRange"),
        "colour": item.get("color"),
        "secondary_ratings": item.get("secondaryRatings"),
        "videos": item.get("videos") or [],
        "syndicated": item.get("isSyndicated"),
    }


def review_statistics(data, pid):
    """Return the requested product's statistics, never a related product's."""
    includes = data.get("includes")
    products = includes.get("products") if isinstance(includes, dict) else None
    product = products.get(pid) if isinstance(products, dict) else None
    if not isinstance(product, dict) or str(product.get("id", pid)) != pid:
        return None
    stats = product.get("filteredReviewStatistics")
    if not isinstance(stats, dict) or not stats:
        return None
    return {
        "average_rating": stats.get("averageOverallRating"),
        "rating_distribution": stats.get("ratingDistribution"),
        "recommended_count": stats.get("recommendedCount"),
        "not_recommended_count": stats.get("notRecommendedCount"),
        "ratings_only_count": stats.get("ratingsOnlyReviewCount"),
        "sub_ratings": stats.get("secondaryRatingsAverages"),
    }


def review_page(data, pid, offset, limit=DEFAULT_REVIEW_LIMIT):
    """Verify the result count and product ownership before computing the next offset."""
    total = data["totalResults"]
    items = [review(r, pid) for r in data["results"]]
    if (
        type(total) is not int
        or total < 0
        or data.get("offset", offset) != offset
        or len(items) > min(limit, max(0, total - offset))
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
        "statistics": review_statistics(data, pid),
        "next_offset": offset + len(items) if offset + len(items) < total else None,
    }

"""Request validation for single products and ordered batches."""

from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints, field_validator

PID = Annotated[str, StringConstraints(pattern=r"^[0-9]{1,12}$")]
Keyword = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=150)
]
ReviewSort = Literal["relevance", "recent"]
DEFAULT_REVIEW_SORT: ReviewSort = "relevance"
MAX_REVIEW_PAGE = 100
MAX_REVIEWS = 500


class Searches(BaseModel, extra="forbid"):
    keywords: list[Keyword] = Field(
        min_length=1, max_length=20, examples=[["white tshirt", "blue jeans"]]
    )
    page: int = Field(default=1, ge=1, le=1000)


class Products(BaseModel, extra="forbid"):
    product_ids: list[PID] = Field(
        min_length=1, max_length=20, examples=[["204887432", "204813618"]]
    )

    @field_validator("product_ids", mode="before")
    @classmethod
    def ids(cls, ids):
        """Accept integer IDs without treating booleans as numbers."""
        if isinstance(ids, list):
            return [str(i) if type(i) is int else i for i in ids]
        return ids


class DetailRequests(Products):
    product_ids: list[PID] = Field(
        min_length=1,
        examples=[["211638467", "204887432"]],
        description="One or more UK product IDs. Duplicates keep their input positions.",
    )
    country: Literal["GB"] = "GB"
    currency: Literal["GBP"] = "GBP"
    view: Literal["full", "compact", "stock"] = Field(
        default="full",
        description="Full page fields, compact product data, or just price and inventory.",
    )


class ReviewRequests(Products):
    sort: ReviewSort = DEFAULT_REVIEW_SORT
    limit: int = Field(
        default=10,
        ge=1,
        le=MAX_REVIEW_PAGE,
        description="Reviews per product on this page",
    )
    offset: int = Field(default=0, ge=0, le=100000)


class ExpandedRequests(Products):
    sort: ReviewSort = DEFAULT_REVIEW_SORT
    max_reviews: int = Field(
        default=MAX_REVIEWS,
        ge=1,
        le=MAX_REVIEWS,
        description="Maximum reviews per product",
    )


class Bulk(Products):
    sort: ReviewSort = DEFAULT_REVIEW_SORT
    product_ids: list[PID] = Field(min_length=2, max_length=20)
    mode: Literal["details", "reviews", "expanded", "enriched"] = "details"
    max_reviews: int = Field(default=10, ge=1, le=MAX_REVIEWS)

# ASOS UK product API

Use **search** to discover product IDs, **details** to check price and availability, **reviews** to page through customer feedback, and **expanded** to get full details and reviews together.

[Run locally](README.md#run-locally) · [Interactive docs](http://127.0.0.1:8000/docs) · [OpenAPI schema](http://127.0.0.1:8000/openapi.json) · [Batch results](#batch-results) · [Errors](#errors)

## Endpoints

| Method | Path | Input | Returns |
| --- | --- | --- | --- |
| GET | `/asos/v1/product/search` | `q`, optional `page` | [One search page](#search) |
| POST | `/asos/v1/product/search` | 1–20 `keywords`, optional `page` | [One page per keyword](#search) |
| GET | `/asos/v1/product/{product_id}/details` | One ID in the path | [Full details](#details) |
| POST | `/asos/v1/product/details` | 1 or more `product_ids`, optional `view`, `country`, `currency` | [Full, compact or stock-only details per ID](#details) |
| GET | `/asos/v1/product/{product_id}/reviews` | One ID, optional `offset`, `max_reviews` and `sort` | [Reviews for one product](#reviews) |
| POST | `/asos/v1/product/reviews` | 1–20 `product_ids`, optional `offset`, `max_reviews` and `sort` | [Reviews per ID](#reviews) |
| GET | `/asos/v1/product/{product_id}/expanded` | One ID, optional `max_reviews` and `sort` | [Full details with reviews](#expanded) |
| POST | `/asos/v1/product/expanded` | 1–20 `product_ids`, optional `max_reviews` and `sort` | [Full details with reviews per ID](#expanded) |

## Making requests

Start the server using the [README](README.md). Set this variable once in the terminal where you run the examples.

```sh
BASE='http://127.0.0.1:8000/asos/v1/product'
```

- The local service requires no API key. A deployment behind a gateway may require authentication.
- The storefront is UK only. Prices are in GBP. Examples use illustrative data and omit some optional fields.
- Use the digits after `/prd/` in an ASOS product URL. For `/prd/211638467#colourWayId-211638474`, send `211638467`. The colour way ID identifies a different field.
- Product IDs contain 1–12 digits. JSON bodies accept strings or integers. Responses use strings for product IDs.
- GET returns a single JSON object. POST takes a JSON object containing an array and returns [ordered results](#batch-results), even for a single input. Send `Content-Type: application/json`. Unknown body fields produce HTTP 422.

## Search

Use `q` for one term or `keywords` for up to 20 terms. Each term must contain 1–150 characters and cannot be blank. `page` starts at 1, defaults to 1 and accepts values up to 1,000. A POST applies the same page number to every keyword.

```sh
curl --compressed --get "$BASE/search" --data-urlencode 'q=blue jeans' --data 'page=1'

curl --compressed "$BASE/search" -H 'Content-Type: application/json' \
  -d '{"keywords":["blue jeans","white tshirt"],"page":1}'
```

**Example GET response** · For POST, read the same object from `items[].data`.

```json
{
  "query": "blue jeans",
  "page": 1,
  "total": 1,
  "page_size": 72,
  "products": [
    {
      "product_id": "204887432",
      "product_code": "12345678",
      "name": "Straight leg jeans",
      "brand": "Example",
      "colour": "Blue",
      "price": 32,
      "original_price": 40,
      "currency": "GBP",
      "url": "https://www.asos.com/example/jeans/prd/204887432",
      "image": "https://images.asos-media.com/products/example/204887432-1.jpg"
    }
  ]
}
```

Use `products[].product_id` for subsequent lookups. `price` reflects the current offer. `original_price` is the price before a reduction. Request the next page while `page × page_size < total` and `page < 1000`. A search with no matches can return `total: 0` and `products: []`.

## Details

GET always returns the full view. Use POST to select a view, including for one ID. A product URL is unnecessary.

```sh
curl --compressed "$BASE/211638467/details"

curl --compressed "$BASE/details" -H 'Content-Type: application/json' \
  -d '{"product_ids":["211638467","204887432"],"view":"full","country":"GB","currency":"GBP"}'

curl --compressed "$BASE/details" -H 'Content-Type: application/json' \
  -d '{"product_ids":[211638467],"view":"compact"}'

curl --compressed "$BASE/details" -H 'Content-Type: application/json' \
  -d '{"product_ids":[211638467,204887432],"view":"stock"}'
```

| POST field | Required | Values and defaults |
| --- | --- | --- |
| `product_ids` | Yes | Nonempty array. The API sets no fixed maximum for details. |
| `view` | No | `full` (default), `compact` or `stock` |
| `country` | No | `GB` only, the default |
| `currency` | No | `GBP` only, the default |

### Choosing a view

**Use `"view":"stock"` for repeat checks of known IDs.** This view requests inventory directly and returns `mode: "stock"`. Each successful item contains `product_id`, `price`, `previous_price`, `discount_percentage`, `currency`, `in_stock` and the same `variants` array as compact. Missing inventory produces a per-item 502 because the inventory response alone cannot confirm the product is absent. A product with `in_stock: false` and a valid price is a successful lookup.

Use one of the other views when you also need product metadata.

| | Full | Compact |
| --- | --- | --- |
| Best for | Product pages, size selection, descriptions and ratings | Price and stock monitoring |
| POST response `mode` | `details` | `compact` |
| Shared fields | `product_id`, `product_code`, `name`, `brand`, `brand_id`, `url`, `images`, `price`, `previous_price`, `discount_percentage`, `currency`, `in_stock`, `variants` | Same field names |
| Variant fields | ID, SKU, size, colour, colour way ID, stock flags and price object | ID, stock flags and numeric current price |
| Colour and images | Colour per variant and storefront image data | Top-level `colour` and image entries with `url`, `colour`, `is_primary` |
| Description and ratings | Included when available | Omitted |

For large arrays, full lookups resolve URLs in groups of up to 100 and then fetch individual product pages. Compact looks up summaries in groups of up to 100, then requests inventory for matched products. Both compact and stock limit each inventory request to 100 IDs. These are internal group sizes. You can send 1,000 IDs in a single details POST.

**Example full GET response** · Full POST adds `"country": "GB"` inside each successful data object.

```json
{
  "product_id": "211638467",
  "product_code": "98765432",
  "name": "Patchwork bomber jacket",
  "brand": "Example",
  "description": "Oversized zip-through jacket",
  "materials": "Cotton blend",
  "price": 80,
  "previous_price": 100,
  "discount_percentage": 20,
  "currency": "GBP",
  "in_stock": true,
  "variants": [
    {
      "variant_id": "211638475",
      "sku": "SKU-M",
      "size": "M",
      "colour": "Multi",
      "colour_way_id": 211638474,
      "in_stock": true,
      "low_stock": false,
      "restocking": false,
      "price": {"current": {"value": 80}}
    }
  ],
  "average_rating": 4.5,
  "review_count": 2
}
```

When ASOS lists a size without a stock flag, full details include `missing_inventory_variant_ids` with the affected IDs. An unknown `in_stock` value is `null`. Only `false` means sold out. Compact and stock contain only variants supplied by the inventory endpoint.

Full details also expose `product_type`, `gender`, `fit`, `country_of_manufacture`, `brand_description`, `size_and_fit`, `care`, `size_guide`, `media`, `categories`, `rating_distribution`, `sub_ratings` and `review_summary`. Optional values may be `null`. Full details return rating statistics and the review summary only. Use [expanded](#expanded) for individual reviews alongside product details.

**Example compact POST response**

```json
{
  "mode": "compact",
  "succeeded": 1,
  "failed": 0,
  "items": [
    {
      "product_id": "211638467",
      "ok": true,
      "data": {
        "product_id": "211638467",
        "product_code": "98765432",
        "name": "Patchwork bomber jacket",
        "brand": "Example",
        "brand_id": 123,
        "url": "https://www.asos.com/example/jacket/prd/211638467",
        "images": [],
        "colour": "Multi",
        "price": 80,
        "previous_price": 100,
        "discount_percentage": 20,
        "currency": "GBP",
        "in_stock": true,
        "variants": [
          {"variant_id": "211638475", "in_stock": true, "low_stock": false, "restocking": false, "price": 80}
        ]
      }
    }
  ]
}
```

## Reviews

Request customer reviews without downloading product details. GET and POST default to **25 reviews per product**. Set `max_reviews` to any positive integer or use `max_reviews=all` (JSON `"max_reviews":"all"`) to fetch all remaining reviews. The older `limit` parameter still works as an alias. Supply only one of the two. The optional `offset` skips that many reviews and defaults to 0. POST accepts 1–20 IDs and applies the same settings to each product.

Each upstream request fetches at most 100 reviews. The API combines pages into one response, with up to three follow-up requests in flight per product. Large requests take longer and use more memory. For large exports, use `max_reviews=100` and follow `next_offset` to save results incrementally. If a later page fails or the listing changes, check `error` and resume at `next_offset` when available.

Omit `sort` or use `sort=relevance` for the default ASOS ranking. Set `sort=recent` for newest submissions first. The storefront orders the entire listing before applying the offset and limit. Keep the same sort when following `next_offset`. New reviews can shift offsets between calls, so deduplicate by `review_id` during long exports.

```sh
curl --compressed "$BASE/202915566/reviews?offset=0&max_reviews=150"

curl --compressed "$BASE/reviews" -H 'Content-Type: application/json' \
  -d '{"product_ids":["202915566","209751496"],"offset":0,"max_reviews":25,"sort":"recent"}'
```

**Example GET response** · Optional review fields may be null.

```json
{
  "product_id": "211638467",
  "offset": 0,
  "total": 2,
  "reviews": [
    {
      "review_id": "901",
      "product_id": "211638467",
      "rating": 5,
      "title": "Good fit",
      "text": "Roomy enough for a jumper.",
      "locale": "en-GB",
      "recency": "2 days ago",
      "submitted_at": "2026-10-10T12:00:00Z",
      "recommended": true,
      "photos": [],
      "badges": null
    },
    {
      "review_id": "902",
      "product_id": "211638467",
      "rating": 4,
      "title": null,
      "text": "Warm and comfortable.",
      "locale": "en-GB",
      "recency": null,
      "submitted_at": null,
      "recommended": true,
      "photos": [],
      "badges": null
    }
  ],
  "family_reviews": false,
  "summary": null,
  "statistics": {
    "average_rating": 4.5,
    "rating_distribution": null,
    "recommended_count": 1,
    "not_recommended_count": 0,
    "ratings_only_count": 0,
    "sub_ratings": null
  },
  "next_offset": null
}
```

The optional `statistics` object covers the requested product and can be null. Reviews also include `rating_range`, `ratings_only`, `secondary_ratings` (such as size, comfort and quality), `colour`, `videos` and `syndicated` when available. A star-only rating can have null title and text.

Follow each product’s `next_offset` until it is `null`. For example, if a page returns `next_offset: 10`, request `/211638467/reviews?offset=10`. Products can finish at different times. When `family_reviews` is true, a review may carry a related product’s ID.

## Expanded

Returns full details plus individual reviews. The default is ASOS relevance order. Set `sort=recent` for newest first. Recent sorting fetches reviews from the reviews endpoint because the page preview uses relevance order. `max_reviews` limits the number of reviews **per product**. It accepts 1–500 and defaults to **10** for GET and POST. POST accepts 1–20 IDs. Use [reviews](#reviews) for more than 500 reviews.

```sh
curl --compressed "$BASE/211638467/expanded?max_reviews=1"

curl --compressed "$BASE/expanded" -H 'Content-Type: application/json' \
  -d '{"product_ids":["211638467","204887432"],"max_reviews":10}'
```

**Example GET response** · The nested `details` and `reviews` use the shapes shown above.

```json
{
  "product_id": "211638467",
  "details": {"product_id": "211638467", "name": "Patchwork bomber jacket", "review_count": 2},
  "reviews": [{"review_id": "901", "rating": 5, "text": "Roomy enough for a jumper."}],
  "total_reviews": 2,
  "complete": false,
  "next_offset": 1,
  "error": null
}
```

Here the request succeeded and stopped at `max_reviews=1`. To continue without fetching the product again, call `GET /asos/v1/product/211638467/reviews?offset=1`.

| Result | Meaning |
| --- | --- |
| `complete: true` | All reported reviews were collected, including when there are zero reviews. |
| `complete: false`, `error: null` | The requested limit was reached. Use `next_offset` for more reviews. |
| `error` contains a message | A review request failed, changed or contained duplicates. Keep the available details. If the first review request fails, `total_reviews` can be null. Resume at `next_offset` when present. It counts consumed positions, including duplicate reviews. |

## Batch results

Every POST returns `mode`, `succeeded`, `failed` and `items` after the request passes validation. Items follow input order. The service fetches duplicate inputs once and repeats their results. For example, `[12,13,12]` produces three items and the counts include both occurrences of `12`.

- Search items identify the input with `keyword`. All other operations use `product_id`.
- When `ok` is true, read `data`. When it is false, check `status` and `error`. Partial reviews and expanded results retain `data` and put the error in `data.error`.
- A batch with both successes and failures returns HTTP 207. A batch with no successful items returns HTTP 502. Inspect the items in either case.

**Example HTTP 207** · One product has no reviews and the other could not be found.

```json
{
  "mode": "reviews",
  "succeeded": 1,
  "failed": 1,
  "items": [
    {
      "product_id": "12",
      "ok": true,
      "data": {
        "product_id": "12", "offset": 0, "total": 0, "reviews": [],
        "family_reviews": false, "summary": null, "next_offset": null
      }
    },
    {"product_id": "13", "ok": false, "status": 404, "error": "Resource not found"}
  ]
}
```

## Errors

| HTTP status | Meaning | What to do |
| --- | --- | --- |
| 200 | Successful lookup or all batch items succeeded | For expanded responses, check `complete` if you need every review. |
| 207 | Mixed batch or partial reviews or expanded GET | Keep successful data and inspect errors. |
| 404 | Resource missing | Verify the product ID. POST records this status on the item. |
| 422 | Invalid request | Read `detail[].loc` and `detail[].msg`. Fix the request before resending. |
| 502 | Invalid upstream data, transport error or all batch items failed | Inspect `error` or each failed item. |
| 503 | Upstream unavailable or access paused | Respect the pause. Resolve access restrictions before retrying. |
| 504 | Timeout or connection failure | Retry only affected IDs once connectivity recovers. |

A failed single lookup returns an object such as `{"error":"Resource not found"}`. A validation error rejects the entire request, even if only one array entry is invalid.

## Compatibility

Existing clients can use the older `/v1/asos/products` prefix and GET `/{product_id}/enriched` as an alias for expanded. POST `/bulk` accepts 2–20 `product_ids`, `mode` of `details` (default), `reviews`, `expanded` or `enriched`, `max_reviews` of 1–500 (default 10), and `sort` of `relevance` (default) or `recent` for modes that return reviews. For new integrations, use the operation-specific POST routes in the [endpoint table](#endpoints).

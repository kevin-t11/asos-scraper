# Product endpoints

Base path `/asos/v1/product` · UK only · Prices in GBP

Use GET for one result and POST with `Content-Type: application/json` for arrays. IDs contain 1–12 digits. POST also accepts integers and returns IDs as strings. Extra body fields produce HTTP 422.

| Operation | GET example | POST path | Example JSON body |
| --- | --- | --- | --- |
| Search | `/search?q=blue%20jeans&page=1` | `/search` | `{"keywords":["blue jeans","tshirt"],"page":1}` |
| Full details | `/211638467/details` | `/details` | `{"product_ids":["211638467","204887432"]}` |
| Compact details | POST only | `/details` | `{"product_ids":[211638467],"view":"compact"}` |
| Review page | `/211638467/reviews?offset=0` | `/reviews` | `{"product_ids":[211638467],"offset":0}` |
| Details and reviews | `/211638467/expanded?max_reviews=10` | `/expanded` | `{"product_ids":[211638467],"max_reviews":10}` |

## Choose a response

**Search** accepts 1–20 keywords of 1–150 characters. `page` defaults to 1 and allows 1–1,000. Each result contains `query`, `page`, `total`, `page_size` and `products`. Cards include the ID, code, name, brand, colour, URL, image and current and original prices.

**Details** accepts one or more IDs with no fixed array maximum. Use `view` to control the fields. Optional `country` and `currency` accept only `GB` and `GBP`. The default is `full`.

| Field group | Full | Compact |
| --- | --- | --- |
| Product | ID, code, name, brand, brand ID, URL, images | Same core fields plus colour |
| Price and inventory | Price, currency, previous price, discount percentage, availability | Same |
| Variants | ID, SKU, size, colour, colour way ID, availability, low stock, restocking, price object | ID, availability, low stock, restocking, current price value |
| Page data | Description, brand description, fit, size guide, materials, care, manufacture country, type, gender, media, categories | Omitted |
| Ratings | Average, count, distribution, sub-ratings, summary | Omitted |

Full POST includes `country` and uses response mode `details`. It resolves paths in groups of up to 100, then reads individual product pages. Compact uses catalogue and inventory requests in groups of 10 and returns mode `compact`. Unavailable optional fields can be null. Use expanded for individual review text.

**Reviews** accepts 1–20 IDs. `offset` defaults to 0 and allows 0–100,000. Each page contains `product_id`, `offset`, `total`, up to ten `reviews`, `family_reviews`, `summary` and `next_offset`. Follow each product’s own `next_offset` until null. A family review can reference a related product ID.

**Expanded** accepts 1–20 IDs. `max_reviews` allows 1–500 per product and defaults to 500. Results include `product_id`, `details`, `reviews`, `total_reviews`, `complete`, `next_offset` and `error`. A requested cap can leave `complete` false with no error. Continue via the reviews endpoint. A later page failure preserves the reviews collected so far and sets `error`.

## Read batch results

GET returns the data object directly. POST preserves order and repeats duplicates in the output. Counts include every input position. Search items use `keyword` in place of `product_id`.

Example mixed response with illustrative IDs and HTTP 207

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

- **200** indicates success. **207** means mixed batch results or a single expanded result with partial reviews. **502** also covers batches where every item failed.
- Check `items[].ok`. Failed lookups include `status` and `error`. A partial expanded item has `ok: false` and retains `data.error` and usable data.
- Single lookup errors return `{"error":"..."}` with 404 for missing resources, 502 for response or transport errors, 503 for upstream unavailability or paused access, and 504 for timeouts or connection failures. Validation errors use 422 with `detail`.

## Compatibility

Existing clients can use the older `/v1/asos/products` prefix, GET `/{product_id}/enriched` and POST `/bulk`. The latter accepts 2–20 IDs, `mode` of `details` (default), `reviews`, `expanded` or `enriched`, and `max_reviews` of 1–500 (default 10). Use the operation-specific POST routes above for new clients.

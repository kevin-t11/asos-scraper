# ASOS UK product API

Search ASOS UK, check prices and stock in GBP, and fetch product reviews. The FastAPI service supports single lookups and ordered batches.

[API reference and response examples](API.md) · [Benchmarks](PERFORMANCE.md) · [Interactive docs](http://127.0.0.1:8000/docs)

## Run locally

Use Python 3.11–3.14. From the project directory, run

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python app.py
```

Open [localhost:8000/docs](http://127.0.0.1:8000/docs) or try the examples below in a second terminal. The API has no built-in authentication. Keep it local or use an authenticated gateway.

## Endpoints

All paths start with `/asos/v1/product`. Use the digits after `/prd/` in an ASOS URL as the product ID.

| GET one | POST a batch | Result |
| --- | --- | --- |
| [`/search?q=jeans&page=1`](API.md#search) | `/search` · 1–20 keywords | Product cards with IDs, prices and images |
| [`/{id}/details`](API.md#details) | `/details` · 1 or more IDs | Full product details with ratings and review summary only |
| [`/{id}/reviews`](API.md#reviews) | `/reviews` · 1–20 IDs | Individual reviews, **25 per product** by default |
| [`/{id}/expanded`](API.md#expanded) | `/expanded` · 1–20 IDs | Full details plus **10 reviews per product** by default |

```sh
BASE='http://127.0.0.1:8000/asos/v1/product'

curl --compressed "$BASE/search?q=jeans&page=1"
curl --compressed "$BASE/210431789/details"
curl --compressed "$BASE/210431789/reviews?max_reviews=100&sort=recent"
curl --compressed "$BASE/210431789/expanded?max_reviews=5"

curl --compressed "$BASE/details" -H 'Content-Type: application/json' \
  -d '{"product_ids":["210431789","211056899"],"view":"stock"}'

curl --compressed "$BASE/reviews" -H 'Content-Type: application/json' \
  -d '{"product_ids":["210431789","211056899"],"max_reviews":100}'
```

**Batch results** preserve input order. Send `keywords` for search and `product_ids` for other endpoints. Check each `items[].ok` and read `items[].data` for results. HTTP 207 indicates partial success. [Handling errors](API.md#errors)

### Choosing what to fetch

- **Details** defaults to `full`. For POST, choose `view: "stock"` for prices and inventory or `view: "compact"` to include names, brands, images and URLs. [Compare fields](API.md#choosing-a-view)
- **Reviews** accepts any positive `max_reviews` or `"all"`. For large exports, request 100 at a time and pass each product’s `next_offset` as `offset` until it is `null`. The older `limit` parameter still works.
- **Expanded** accepts `max_reviews` from 1 to 500. Both review endpoints use ASOS relevance by default. Set `sort=recent` for newest first.

## Configuration

No proxy is required. To customize settings, run `cp -n .env.example .env`, edit `.env` and restart. Existing environment variables take precedence. Keep credentials in the ignored `.env` file.

| Setting | Default | Purpose |
| --- | --- | --- |
| `ASOS_UK_RPS` | `1` | Upstream requests per second across all workers, from 1 to 20 |
| `ASOS_DISABLE_CACHE` | `0` | Set to `1` for fresh lookups |
| `ASOS_PROXY_URL` | Empty | Optional fixed Webshare proxy |
| `ASOS_REVIEWS_DIRECT` | `0` | Set to `1` for direct review calls with the configured proxy as a network fallback |

Use `python app.py --workers 4` (the default) to share one rate limit across workers. Access restrictions pause all workers. See [all settings](.env.example) and [operating notes](PERFORMANCE.md#reliability-and-remaining-constraints).

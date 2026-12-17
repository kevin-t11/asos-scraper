# ASOS UK product API

Search the UK storefront, fetch full details, compact records or stock updates, and read reviews in GBP. Python and FastAPI serve both individual lookups and ordered batches. Runs without a database, browser or JavaScript runtime.

[Endpoint reference](API.md) · [Interactive docs](http://127.0.0.1:8000/docs) · [OpenAPI JSON](http://127.0.0.1:8000/openapi.json)

## Run locally

Use Python 3.11–3.14. Run these commands from this directory.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python app.py
```

In another terminal, request one full product. This makes a live UK lookup.

```sh
curl --compressed http://127.0.0.1:8000/asos/v1/product/details \
  -H 'Content-Type: application/json' \
  -d '{"product_ids":["211638467"],"view":"full"}'
```

The app has no built-in authentication. Keep it on loopback or behind an authenticated gateway.

## Reducing request cost

Use [the smallest view that contains the fields you need](API.md#choosing-a-view). Search already includes the listed price. For known IDs, group them in one POST to `/asos/v1/product/details`.

| Need | View | Expected starts for 100 cold, matched IDs |
| --- | --- | --- |
| Prices, availability and variant IDs | `stock` | 1 inventory call |
| Also names, brands, images and product URLs | `compact` | 1 summary call and 1 inventory call |
| Also sizes, descriptions and ratings | `full` | 1 summary call and 100 product pages |

These estimates assume complete responses, fresh URLs and no redirects or retries. For review samples, set `max_reviews` explicitly on expanded requests. Reviews and expanded results default to ASOS relevance order, which lets expanded requests reuse embedded reviews. Set `sort=recent` for newest first. Expanded requests fetch up to 100 reviews per upstream page. For feedback alone, [request reviews directly](API.md#reviews) with `limit=100` to skip the product page.

To use the configured primary proxy only as a network fallback for review API requests, set `ASOS_REVIEWS_DIRECT=1`. Review calls then use the server's own IP first. Search, product pages and catalogue lookups keep their usual routing. A denial or rate limit still pauses all routes.

If your freshness requirements allow, use `ASOS_DISABLE_CACHE=0`. Stock rows are reusable for 30 seconds, summaries and full details for 60 seconds, and review pages for 120 seconds. Each worker caches up to 1,024 ten-review pages separately from product data. Larger pages use more slots. A single worker gives repeated requests the best chance of hitting the same cache. All workers already share the same start budget.

For large jobs, split inputs into manageable batches and retry only failed IDs after resolving the cause. The service buffers the entire ordered response. Apply request size limits and timeouts at the gateway appropriate to the chosen view and upstream rate.

[Live and offline benchmarks and operating notes](PERFORMANCE.md)

## Configuration

The API loads `.env` next to `app.py` at startup, even when launched from another directory. Existing environment variables take precedence. Restart the server after editing the file.

To create a local configuration without overwriting an existing one, run this from the project directory.

```sh
cp -n .env.example .env
chmod 600 .env
```

The [example file](.env.example) uses the default settings and leaves both proxy URLs blank. For Webshare, set `ASOS_PROXY_URL` to a fixed URL from your account. Replace any `{slot}` placeholder with a numeric slot and URL-encode special characters in credentials. Leave `ASOS_FALLBACK_PROXY_URL` empty unless you have a separate backup.

## Worker settings

Run `python app.py` to start four workers on `127.0.0.1:8000`. The parent creates [one clock in shared memory](src/sessions/rate_limit.py) and passes it to every worker, including replacements. Use this launcher for multiple workers. Starting multiple workers directly with the Uvicorn CLI skips that setup and the app rejects the configuration.

```sh
python app.py --workers 4 --host 127.0.0.1 --port 8000
```

Set `ASOS_UK_RPS` to the **total** rate for one server. Each POST stays on one worker, which can use all available capacity. Concurrent requests share that budget across workers. Retries, redirects, catalogue lookups and proxy requests all count.

For one worker, use `python app.py --workers 1` or `python -m uvicorn app:app --workers 1`. Independent server launches have separate clocks, even on the same machine. HTTP sessions and caches remain local to each worker.

| Variable | Default | Effect |
| --- | --- | --- |
| `ASOS_UK_RPS` | `1` | Total upstream starts per second across workers, 1–20. |
| `ASOS_DISABLE_CACHE` | `0` | Set to `1` to disable reuse of completed results and URLs. Concurrent identical lookups still share work. |
| `ASOS_STREAM_PAGES` | `1` | Stop downloading when all five product datasets are present and valid. Set to `0` for the entire page. |
| `ASOS_PROXY_URL` | unset | Fixed Webshare HTTP(S) proxy at `p.webshare.io`. Defaults to direct access. |
| `ASOS_REVIEWS_DIRECT` | `0` | Set to `1` to request reviews directly and use `ASOS_PROXY_URL` for one retry after a timeout, connection failure or dropped HTTP/2 stream without a response. |
| `ASOS_POOL` | `1` | Use separate page and catalogue connections with a primary proxy. |
| `ASOS_FALLBACK_PROXY_URL` | unset | Fixed Webshare backup for timeouts and connection failures only. |

Git ignores `.env`. Keep credentials out of `.env.example` and other tracked files.

## Project structure

[app.py](app.py) starts the workers and shares the request clock. [src/server.py](src/server.py) starts FastAPI, opens the shared resources and registers the routes.

| Where to look | What belongs there |
| --- | --- |
| [src/routes/](src/routes/) | GET and POST handlers for [search](src/routes/search.py), [details](src/routes/details.py), [reviews](src/routes/reviews.py) and [expanded](src/routes/expanded.py). Older aliases live in [legacy.py](src/routes/legacy.py). Register new handlers in [`__init__.py`](src/routes/__init__.py). |
| [src/schemas.py](src/schemas.py) | Request fields, defaults and validation limits |
| [src/services/products.py](src/services/products.py) | Product lookups, cache handling, retries and review pagination |
| [src/asos/](src/asos/) | Storefront requests, catalogue lookups and streamed product pages |
| [src/parsers/](src/parsers/) | Extract search cards, product fields and reviews from ASOS responses |
| [src/sessions/](src/sessions/) | Connection pool recovery and shared rate limiting |
| [src/utils/batching.py](src/utils/batching.py) | Deduplicate inputs, bound concurrent work and restore result order |
| [src/config.py](src/config.py) · [src/errors.py](src/errors.py) | Project paths, environment loading, proxy validation and shared errors |

For example, follow a full details request from [the route](src/routes/details.py) to [`prepare_full` and `details`](src/services/products.py). The service resolves URLs through [the catalogue](src/asos/catalogue.py), fetches each page through [the transport](src/asos/transport.py) and extracts fields with [the product parser](src/parsers/product.py).

## Access and recovery

The HTTP client identifies itself as `OlostepProductClient` and accepts gzip, deflate, Brotli and Zstandard. A 503 with `Retry-After` pauses new starts for that interval. HTTP 401, 403, 429, 451 or a detected denial page pauses all workers. If the limiter is unavailable, the API refuses new starts.

A replacement worker inherits active pauses. Stopping the entire server clears all timing and pause state. Resolve access restrictions and respect any remaining cooldown before restarting.

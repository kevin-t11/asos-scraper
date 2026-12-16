# ASOS UK product API

Search the UK storefront, fetch full or compact product details, and read reviews in GBP. Python and FastAPI serve both individual lookups and ordered batches. No browser, Redis or JavaScript runtime is required.

[Endpoint reference](API.md) · [Interactive docs](http://127.0.0.1:8000/docs) · [OpenAPI JSON](http://127.0.0.1:8000/openapi.json)

## Run locally

Use Python 3.11–3.14. Run these commands from this directory.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m uvicorn app:app --host 127.0.0.1 --port 8000 --workers 1
```

In another terminal, request one full product. This makes a live UK lookup.

```sh
curl --compressed http://127.0.0.1:8000/asos/v1/product/details \
  -H 'Content-Type: application/json' \
  -d '{"product_ids":["211638467"],"view":"full"}'
```

The app has no built-in authentication. Keep it on loopback or behind an authenticated gateway.

## Configuration

Export variables in the server shell before startup. One process shares a single rate limit across requests, redirects, retries and proxies. Keep one worker and one instance unless you coordinate the total rate externally.

| Variable | Default | Effect |
| --- | --- | --- |
| `ASOS_UK_RPS` | `1` | Upstream starts per second, 1–20. Stay within the approved total. |
| `ASOS_DISABLE_CACHE` | `0` | Set to `1` to disable reuse of completed results and URLs. Concurrent identical lookups still share work. |
| `ASOS_STREAM_PAGES` | `1` | Stop downloading when all five product datasets are present and valid. Set to `0` for the entire page. |
| `ASOS_PROXY_URL` | unset | Fixed Webshare HTTP(S) proxy at `p.webshare.io`. Defaults to direct access. |
| `ASOS_POOL` | `1` | Use separate page and catalogue connections with a primary proxy. |
| `ASOS_FALLBACK_PROXY_URL` | unset | Fixed Webshare backup for timeouts and connection failures only. |

Supply proxy URLs through your environment or secret manager. Resolve any slot placeholder first. Never commit credentials.

## How it works

- [app.py](app.py) validates inputs and defines the routes. [batching.py](batching.py) uses `run_many` to fetch distinct values once and restore input order.
- [client.py](client.py) uses `prepare_full` to resolve paths and `details` to read each page. `collect` combines details with paginated reviews. [catalogue.py](catalogue.py) joins summary and stock rows by ID.
- [transport.py](transport.py) manages HTTP/2, compression, connection recovery and pacing. [product_stream.py](product_stream.py) stops at a complete script boundary. [parsers.py](parsers.py) reads embedded JSON and extracts plain text without executing scripts.

The HTTP client identifies itself as `OlostepProductClient` and accepts gzip, deflate, Brotli and Zstandard. A 503 with `Retry-After` pauses new starts for that interval. HTTP 401, 403, 429, 451 or a detected denial page stops new upstream requests for the worker. Resolve the access issue before restarting.

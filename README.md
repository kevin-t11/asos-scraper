# ASOS UK product API

Search the UK storefront, fetch full or compact product details, and read reviews in GBP. Python and FastAPI serve both individual lookups and ordered batches. No browser, Redis or JavaScript runtime is required.

[Endpoint reference](API.md) · [Interactive docs](http://127.0.0.1:8000/docs) · [OpenAPI JSON](http://127.0.0.1:8000/openapi.json)

## Run locally

Use Python 3.11–3.14. Run these commands from this directory.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m uvicorn app:app --host 127.0.0.1 --port 8000 --workers 4
```

In another terminal, request one full product. This makes a live UK lookup.

```sh
curl --compressed http://127.0.0.1:8000/asos/v1/product/details \
  -H 'Content-Type: application/json' \
  -d '{"product_ids":["211638467"],"view":"full"}'
```

The app has no built-in authentication. Keep it on loopback or behind an authenticated gateway.

## Configuration

The API loads `.env` next to `app.py` at startup, even when launched from another directory. Existing environment variables take precedence. Restart the server after editing the file.

To create a local configuration without overwriting an existing one, run this from the project directory.

```sh
cp -n .env.example .env
chmod 600 .env
```

The [example file](.env.example) uses the default settings and leaves both proxy URLs blank. For Webshare, set `ASOS_PROXY_URL` to a fixed URL from your account. Replace any `{slot}` placeholder with a numeric slot and URL-encode special characters in credentials. Leave `ASOS_FALLBACK_PROXY_URL` empty unless you have a separate backup.

## Worker settings

The startup command launches four Uvicorn workers. Set `ASOS_UK_RPS` to the **total** allowed request starts per second. One active worker can use the entire budget. When several workers have work, they compete for the next available start. Retries, redirects, catalogue lookups and proxy requests all count.

Each POST stays on one worker. Send multiple concurrent requests to use several workers. Use `--workers 1` for a single process with the same rate limit.

[rate_limit.py](rate_limit.py) coordinates workers through `.asos-rate.sqlite3` next to the application. Use a writable local directory on one host. Separate machines and containers with isolated filesystems have independent limits. The database holds timing and access state only. Product caches and HTTP connections remain local to each worker.

| Variable | Default | Effect |
| --- | --- | --- |
| `ASOS_UK_RPS` | `1` | Total upstream starts per second across workers, 1–20. |
| `ASOS_DISABLE_CACHE` | `0` | Set to `1` to disable reuse of completed results and URLs. Concurrent identical lookups still share work. |
| `ASOS_STREAM_PAGES` | `1` | Stop downloading when all five product datasets are present and valid. Set to `0` for the entire page. |
| `ASOS_PROXY_URL` | unset | Fixed Webshare HTTP(S) proxy at `p.webshare.io`. Defaults to direct access. |
| `ASOS_POOL` | `1` | Use separate page and catalogue connections with a primary proxy. |
| `ASOS_FALLBACK_PROXY_URL` | unset | Fixed Webshare backup for timeouts and connection failures only. |

Git ignores `.env`. Keep credentials out of `.env.example` and other tracked files.

## How it works

- [app.py](app.py) validates inputs and defines the routes. [batching.py](batching.py) uses `run_many` to fetch distinct values once and restore input order.
- [client.py](client.py) uses `prepare_full` to resolve paths and `details` to read each page. `collect` combines details with paginated reviews. [catalogue.py](catalogue.py) joins summary and stock rows by ID.
- [transport.py](transport.py) manages HTTP/2, compression and connection recovery. [product_stream.py](product_stream.py) stops at a complete script boundary. [parsers.py](parsers.py) reads embedded JSON and extracts plain text without executing scripts.

The HTTP client identifies itself as `OlostepProductClient` and accepts gzip, deflate, Brotli and Zstandard. A 503 with `Retry-After` pauses new starts for that interval. HTTP 401, 403, 429, 451 or a detected denial page pauses new starts across all workers, including after a restart. If the limiter is unavailable, the API refuses new starts.

After the upstream access issue has been resolved, stop all workers and clear only the recorded denial before restarting. This preserves the current rate and any remaining cooldown.

```sh
sqlite3 .asos-rate.sqlite3 'UPDATE pacing SET stop = NULL WHERE id = 1'
```

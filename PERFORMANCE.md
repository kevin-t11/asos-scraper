# ASOS UK scraper performance

## Live test on 17 December 2026

One UK search sample supplied 1,000 distinct product IDs across multiple categories. Each mode received the same ordered IDs in a single FastAPI POST. The test used one worker, fresh HTTP sessions for each mode, the same Webshare datacenter proxy, a shared cap of 20 upstream starts per second, streaming enabled and completed caches disabled. Timings include the upstream calls, parsing and in-process gzip API response. They exclude the client network hop, discovery and separate diagnostics. These are individual observations, not latency percentiles.

| View | Elapsed | Products/s | Upstream starts | Proxy bytes sent + received | Compressed API response bytes | Successful products |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Full | 55.57 s | 18.0 | 1,010 | 63,822,665 | 860,553 | 1,000 |
| Compact | 6.13 s | 163.2 | 20 | 463,188 | 155,319 | 1,000 |
| Stock | 4.08 s | 245.3 | 10 | 307,149 | 57,479 | 1,000 |

A local byte counter measured the TCP payload between the scraper and the configured proxy in each direction, including tunnel setup and TLS overhead. Provider accounting may differ. Multiply the proxy bytes by the plan's cost per GB and divide by 1,000,000,000 for a decimal-GB allocation. The full run recorded 44,197,172 bytes in curl's body counter, considerably less than the 63,822,665 proxy bytes. Data can already be in transit when the parser stops a stream.

The original live stock batch size was ten. Stock took 17.93 s and 416,753 proxy bytes. Compact took 19.17 s and 568,020 bytes. After one 100-ID stock request returned all 100 matching records, both modes were retested with groups of 100. The table uses those retests and the original full run, which had no inventory requests. All three runs completed without retries or redirects.

Success required a matching ID, numeric GBP price and boolean product availability. Prices and product availability agreed across all 1,000 products. Stock and compact matched on 7,493 variants. Full returned 7,497 sizes, including four with no inventory. Four shared variants on two products had differing availability or restocking flags between snapshots. A live recheck of the six affected products confirmed the missing inventory IDs and found matching flags for all shared variants. The recheck verified the new `missing_inventory_variant_ids` field after the timed full run.

## Reproduce the offline measurements

Run these commands in the project virtual environment. They use simulated catalogue responses and a loopback HTTP server. They require no ASOS connection, credentials or proxy traffic.

```sh
python -m unittest discover -v
python -m tests.benchmark
```

The baseline is commit `fd2d7f0`. Each measurement starts with a new service and caching disabled. The [fixture](tests/test_products.py) returns a simple summary and one variant per ID. All requested IDs exist. The [benchmark](tests/benchmark.py) measures bytes and latency in separate runs.

| View | Starts for 1,000 IDs | Upstream gzip body bytes | Client gzip body bytes | Median time for 100 IDs |
| --- | ---: | ---: | ---: | ---: |
| Original compact | 200 | 33,717 | 8,810 | 2.10 s |
| Compact | 20 | 10,470 | 8,810 | 0.21 s |
| Stock only | 10 | 4,458 | 5,888 | 0.11 s |

The latency run uses the existing limiter at 20 starts per second, a fixed 100 ms delay per call and the median of three runs. Compact previously sent one summary and one inventory request sequentially for every ten IDs. It now combines up to 100 IDs per summary or inventory request and overlaps up to four catalogue transfers per worker. At one start per second, pacing will dominate transfer latency.

The byte comparison uses gzip level 4 per synthetic response. Actual product names, image lists, variant counts, compression, retries and proxy billing can change the savings significantly. Use billed traffic to estimate the monetary savings from the 90% reduction in compact request count.

## Check real traffic

On graceful shutdown, Uvicorn logs `ASOS worker totals` once per worker. Sum counters across workers for the same run. Use separate windows with comparable product mixes, cache settings and rates.

- `starts` includes every granted transfer, even redirect hops. `requests` counts initial hops including retries. Check `retries`, `blocked_starts` and `http_*` before interpreting a low byte count.
- `download_bytes` uses [libcurl's downloaded body counter](https://curl.se/libcurl/c/CURLINFO_SIZE_DOWNLOAD_T.html) for responses including partial transfers where curl reports a size. It excludes headers and transport overhead. Compare `summary_bytes`, `stock_bytes`, `page_bytes`, `id_bytes`, `search_bytes` and `reviews_bytes` with their matching `*_starts`.
- `stream_stops` counts deliberate early product page stops. A sudden drop alongside rising page bytes can indicate a storefront layout change. Investigate `stock_fallbacks` and missing fields before increasing throughput.
- `cache_hits` and `catalogue_hits` track completed reuse. `coalesced` and `catalogue_shared` track concurrent reuse within each worker.

Track unique successful IDs, failed IDs, elapsed time and billed proxy bytes for each job. Divide billed bytes by unique successes to compare costs. Use the proxy provider's billing report for monetary estimates. A low failure rate and correct prices matter more than raw request throughput.

## Reliability and remaining constraints

- The upstream catalogue is a storefront dependency. Both endpoints accepted groups of 100 in the live test. A failed inventory or summary request can affect up to 100 products. Full lookups can fall back to product URLs.
- The shared clock limits starts across the worker family. Access denials still pause all workers. The scraper honors reported cooldowns, including interrupted 503 responses. Investigate repeated upstream errors before changing the configured rate.
- Completed caches and in-flight work are worker-local. Very large requests retain every result in memory until serialization, and a disconnected caller can leave work running. For recurring bulk exports, a bounded job queue with cancellation, checkpoints and incremental result retrieval would reduce wasted work.
- Live response formats, coverage and tail latency need checking on representative authorized traffic. Compare stock values with full details close together in time, especially for sold-out products and products with multiple prices. The offline suite cannot establish live catalogue limits or availability.

## Provider comparison

[Memo23's ASOS scraper](https://apify.com/memo23/asos-scraper) and [BenThePythonDev's input schema](https://apify.com/benthepythondev/asos-scraper/input-schema) separate listing data from optional product enrichment. Here, listing prices are available from search and inventory checks can skip metadata entirely. [Scrapy's AutoThrottle](https://docs.scrapy.org/en/latest/topics/autothrottle.html) uses latency to slow down under load and prevents error responses from accelerating requests. This service retains its existing shared rate cap and explicit cooldowns. The live measurements above used this scraper and the ASOS UK storefront.

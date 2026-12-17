"""Check streaming, rate pauses, and bandwidth accounting without reaching ASOS."""

import asyncio
import json
import unittest
from unittest.mock import AsyncMock

from curl_cffi.requests import Response
from curl_cffi.requests.exceptions import Timeout

from src.asos.product_stream import ProductBuffer, request_document
from src.asos.transport import Transport, connection
from src.config import BASE, REVIEWS_PREFIX
from src.errors import SourceError
from src.services.products import ProductService
from src.sessions.rate_limit import StartBlocked
from tests.test_products import page, stock


def response(path, code=200, size=100, **headers):
    r = Response(None)
    r.url = BASE + path
    r.download_size = size
    r.status_code = code
    r.headers.update(headers)
    return r


class Streaming(unittest.IsolatedAsyncioTestCase):
    def test_missing_stock_keeps_reading_through_split_tags(self):
        buf = ProductBuffer("1")
        buf.write(page("1", [stock("2")]).encode())
        self.assertFalse(buf.complete)
        buf.write(
            b"<script>window.asos.pdp.config.stockPriceResponse="
            + json.dumps([stock("1")]).encode()
            + b";</scr"
        )
        self.assertFalse(buf.complete)
        buf.write(b"ipt>tail")
        self.assertTrue(buf.complete)
        self.assertTrue(buf.data.endswith(b"</script>"))

    async def test_real_curl_early_stop_on_loopback(self):
        document = page("1").replace(" = ", " =\n").encode()
        body = document + b"x" * 256000

        async def serve(reader, writer):
            await reader.readuntil(b"\r\n\r\n")
            writer.write(
                f"HTTP/1.1 200 OK\r\nContent-Length: {len(body)}\r\n\r\n".encode()
                + body
            )
            writer.close()

        async with (
            await asyncio.start_server(serve, "127.0.0.1", 0) as server,
            connection(None) as client,
        ):
            port = server.sockets[0].getsockname()[1]
            r, stopped = await request_document(
                client, f"http://127.0.0.1:{port}/prd/1", timeout=2
            )
        self.assertTrue(stopped)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.content, document)
        self.assertEqual(r.pdp_values["product"]["id"], "1")
        self.assertLess(r.download_size, len(body))


class Transfers(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.client = AsyncMock()
        self.transport = Transport(self.client, rps=20)
        self.store = ProductService(self.transport)
        self.addAsyncCleanup(self.store.close)

    async def test_review_timeout_retries_through_primary_proxy_only(self):
        direct, backup = AsyncMock(), AsyncMock()
        direct.get.side_effect = Timeout("Timed out")
        proxy = self.client
        proxy.get.return_value = response(REVIEWS_PREFIX + "1")
        transport = Transport(proxy, backup, direct_reviews=direct, rps=20)
        store = ProductService(transport)
        self.addAsyncCleanup(store.close)
        await store.request(REVIEWS_PREFIX + "1")
        direct.get.assert_awaited_once()
        proxy.get.assert_awaited_once()
        backup.get.assert_not_called()
        self.assertEqual(transport.stats["proxy_retries"], 1)
        self.assertEqual(transport.stats["starts"], 2)

    async def test_direct_reviews_leave_other_routes_on_proxy(self):
        direct = AsyncMock()
        path = REVIEWS_PREFIX + "1"
        direct.get.return_value = response(path)
        self.client.get.return_value = response("/search/")
        transport = Transport(self.client, direct_reviews=direct, rps=20)
        await transport.get(BASE + path)
        await transport.get(BASE + "/search/")
        self.assertEqual(direct.get.await_args.args[0], BASE + path)
        self.assertEqual(self.client.get.await_args.args[0], BASE + "/search/")
        direct.get.assert_awaited_once()
        self.client.get.assert_awaited_once()

    async def test_review_denial_never_switches_to_proxy(self):
        direct = AsyncMock()
        path = REVIEWS_PREFIX + "1"
        direct.get.return_value = response(path, 429, **{"Retry-After": "30"})
        transport = Transport(self.client, direct_reviews=direct, rps=20)
        store = ProductService(transport)
        self.addAsyncCleanup(store.close)
        with (
            self.assertLogs("uvicorn.error.asos", "WARNING"),
            self.assertRaises(SourceError) as err,
        ):
            await store.request(path)
        self.assertEqual(err.exception.status, 503)
        with self.assertRaises(StartBlocked):
            await transport.get(BASE + "/search/")
        self.client.get.assert_not_called()
        direct.get.assert_awaited_once()

    async def test_redirect_counts_both_bodies(self):
        self.client.get.side_effect = [
            response("/prd/1", 302, 42, location="/b/p/prd/1"),
            response("/b/p/prd/1", size=324),
        ]
        await self.store.request("/prd/1")
        self.assertEqual(self.transport.stats["starts"], 2)
        self.assertEqual(self.transport.stats["redirects"], 1)
        self.assertEqual(self.transport.stats["download_bytes"], 366)
        self.assertEqual(self.transport.stats["page_bytes"], 324)

    async def test_search_term_cannot_stop_workers(self):
        self.client.get.return_value = response("/search/?q=captcha")
        await self.store.request("/search/?q=captcha")
        self.assertIsNone(self.transport.stop)

    async def test_denial_stops_other_workers(self):
        worker = Transport(self.client, clock=self.transport.clock)
        r = response("/search/")
        r.content = b"<TITLE> Access Denied </TITLE>"
        self.client.get.return_value = r
        with (
            self.assertLogs("uvicorn.error.asos", "WARNING"),
            self.assertRaises(SourceError) as err,
        ):
            await self.store.request("/search/")
        self.assertEqual(err.exception.status, 503)
        with self.assertRaises(StartBlocked):
            await worker.get(BASE + "/prd/1")
        self.client.get.assert_awaited_once()

    async def test_partial_denial_body_is_checked_before_retry(self):
        async def interrupted(url, **kwargs):
            kwargs["content_callback"](b"<title>Access Denied</title>")
            raise Timeout("Interrupted", response=response("/prd/1"))

        self.transport.stream_pages = True
        self.client.get.side_effect = interrupted
        with (
            self.assertLogs("uvicorn.error.asos", "WARNING"),
            self.assertRaises(SourceError) as err,
        ):
            await self.store.request("/prd/1")
        self.assertEqual(err.exception.status, 503)
        self.client.get.assert_awaited_once()

    async def test_partial_503_honours_cooldown_without_retry(self):
        r = response("/prd/1", 503, 37, **{"Retry-After": "30"})
        self.client.get.side_effect = Timeout("Interrupted", response=r)
        with self.assertRaises(SourceError) as err:
            await self.store.request("/prd/1")
        self.assertEqual(err.exception.status, 503)
        with self.assertRaises(StartBlocked):
            self.transport.clock.try_start()
        self.assertEqual(self.transport.stats["download_bytes"], 37)
        self.client.get.assert_awaited_once()

    async def test_dropped_redirect_to_invalid_host(self):
        self.client.get.return_value = response("/prd/1", 301, location="https://[")
        with self.assertRaises(SourceError):
            await self.store.request("/prd/1")
        self.client.get.assert_awaited_once()

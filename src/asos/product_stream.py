"""Receive the HTML through the complete script carrying the five PDP datasets."""

import re
from urllib.parse import urlsplit

from curl_cffi import CurlECode
from curl_cffi.curl import CURL_WRITEFUNC_ERROR
from curl_cffi.requests.exceptions import RequestException

from src.parsers.product import ASSIGNMENT, FIELDS, datasets, matching_stock

MARKERS = re.compile(ASSIGNMENT.pattern.encode("ascii"))
END = b"</script>"


class ProductBuffer:
    """Buffer chunks only until a complete product script is available."""

    def __init__(self, pid):
        self.pid = pid
        self.data = bytearray()
        self.complete = False
        self.checked = 0
        self.seen = set()
        self.values = None

    def ready(self, end):
        """Require all five datasets and verify that the product matches the URL."""
        # Only scan newly closed scripts. The page may contain many unrelated scripts.
        found = {m[1] for m in MARKERS.finditer(self.data, self.checked, end)}
        self.checked = end + len(END)
        self.seen.update(found)
        if not found or len(self.seen) < len(FIELDS):
            return False
        try:
            values = datasets(self.data[:end].decode("utf-8"))
            row = values["product"]
            stock = matching_stock(values.get("stockPriceResponse"), self.pid)
            if (
                str(row["id"]) == self.pid
                and row.get("name")
                and row.get("productCode") is not None
                and isinstance(row.get("variants"), list)
                and isinstance(values["productDescription"], dict)
                and values["breadcrumbsData"] is not None
                and isinstance(values["ratings"], dict)
                and stock is not None
                and stock["productPrice"]["current"]["value"] is not None
                and stock["productPrice"]["currency"] == "GBP"
                and isinstance(stock.get("isInStock"), bool)
                and isinstance(stock.get("variants"), list)
            ):
                self.values = values
                return True
        except (KeyError, TypeError, AttributeError, ValueError, RecursionError):
            pass
        return False

    def write(self, chunk):
        """Stop curl at a complete script boundary, including tags split across chunks."""
        previous = len(self.data)
        self.data.extend(chunk)
        # Include a closing tag split between chunks. If any dataset is absent,
        # allow the normal full download and stock fallback to run.
        if self.data.find(END, max(0, previous - len(END) + 1)) >= 0:
            end = self.data.rfind(END)
            if self.ready(end):
                del self.data[end + len(END) :]
                self.complete = True
                return CURL_WRITEFUNC_ERROR
        return len(chunk)


async def request_document(session, url, **kwargs):
    """Treat a deliberate early stop as success and propagate all other transfer failures."""
    buf = ProductBuffer(urlsplit(url).path.rsplit("/", 1)[-1])
    try:
        response = await session.get(url, content_callback=buf.write, **kwargs)
    except RequestException as exc:
        if not (
            buf.complete
            and exc.code == CurlECode.WRITE_ERROR
            and exc.response is not None
        ):
            # With a content callback curl does not populate a failed response's
            # body. Keep the prefix for the transport's denial-page check.
            if exc.response is not None and buf.data:
                exc.response.content = bytes(buf.data[:4096])
            raise
        response = exc.response
    if buf.complete:
        # Reuse validated JSON in the product parser instead of decoding it twice.
        response.pdp_values = buf.values
    if buf.data:
        response.content = bytes(buf.data)
    return response, buf.complete

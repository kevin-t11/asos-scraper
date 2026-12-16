"""Receive the HTML through the complete script carrying the five PDP datasets."""

from urllib.parse import urlsplit

from curl_cffi import CurlECode
from curl_cffi.curl import CURL_WRITEFUNC_ERROR
from curl_cffi.requests.exceptions import RequestException

from src.parsers.product import state

MARKERS = tuple(
    b"window.asos.pdp.config." + key + b" = "
    for key in (
        b"stockPriceResponse",
        b"product",
        b"ratings",
        b"breadcrumbsData",
        b"productDescription",
    )
)
END = b"</script>"


class ProductBuffer:
    """Buffer chunks only until a complete product script is available."""

    def __init__(self, pid):
        self.pid = pid
        self.data = bytearray()
        self.complete = False

    def ready(self, end):
        """Require all five datasets and verify that the product matches the URL."""
        if any(self.data.rfind(m, 0, end) < 0 for m in reversed(MARKERS)):
            return False
        # The initial product assignment on some pages contains only an ID.
        # Never stop on that placeholder or on an incomplete script.
        try:
            text = self.data[:end].decode("utf-8")
            row = state(text, "product")
            return (
                isinstance(row, dict)
                and str(row.get("id")) == self.pid
                and bool(row.get("name"))
                and isinstance(row.get("variants"), list)
                and all(
                    state(text, key) is not None
                    for key in (
                        "productDescription",
                        "stockPriceResponse",
                        "breadcrumbsData",
                        "ratings",
                    )
                )
            )
        except (ValueError, RecursionError):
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
            raise
        response = exc.response
    if buf.data:
        response.content = bytes(buf.data)
    return response, buf.complete

"""Storefront failures safe to return to API callers."""


class SourceError(Exception):
    """Safe upstream error and HTTP status for a single lookup."""

    def __init__(self, message, status=502):
        self.message = message
        self.status = status
        super().__init__(message)


class MissingPrice(SourceError):
    def __init__(self):
        super().__init__("Missing product price")

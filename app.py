"""Run `python app.py` for four workers sharing one upstream request budget."""

import argparse
from functools import partial

import uvicorn
from uvicorn.supervisors import Multiprocess

from src.config import load_environment
from src.server import app, worker_app
from src.sessions.rate_limit import SharedClock

__all__ = ["app"]


def main():
    """Pass the same clock to each Uvicorn worker, including replacements."""
    parser = argparse.ArgumentParser(description="ASOS UK product API")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()
    if args.workers < 1:
        parser.error("--workers must be positive")

    if args.workers == 1:
        uvicorn.run(app, host=args.host, port=args.port, workers=1)
        return

    load_environment()
    config = uvicorn.Config(
        partial(worker_app, SharedClock()),
        factory=True,
        host=args.host,
        port=args.port,
        workers=args.workers,
    )
    with config.bind_socket() as sock:
        Multiprocess(config, sockets=[sock]).run()


if __name__ == "__main__":
    main()

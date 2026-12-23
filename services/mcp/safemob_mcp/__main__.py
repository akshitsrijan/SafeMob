"""Run the MCP server with the automatic reporter, or a single reporter cycle."""

import argparse
import asyncio
import logging
import sys

import uvicorn

from . import config
from .client import BackendError
from .server import build_app
from .service import Service


async def _report_once(settings: config.Settings) -> int:
    service = Service(settings)
    try:
        print(f"Stored {await service.run_cycle()} report(s)")
    except BackendError as error:
        print(f"Failed: {error}", file=sys.stderr)
        return 1
    finally:
        await service.close()
    return 1 if service.failing else 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="safemob-mcp", description=__doc__)
    parser.add_argument("command", nargs="?", choices=["serve", "report-once"], default="serve")
    command = parser.parse_args().command
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    # These log full request URLs, which would put addresses in the logs.
    for name in ("httpx2", "httpx", "httpcore2", "anthropic"):
        logging.getLogger(name).setLevel(logging.WARNING)
    try:
        settings = config.load()
    except config.ConfigError as error:
        print(f"Configuration error: {error}", file=sys.stderr)
        return 2
    if command == "report-once":
        return asyncio.run(_report_once(settings))
    uvicorn.run(build_app(settings), host=settings.host, port=settings.port, access_log=False, log_level="warning")
    return 0


if __name__ == "__main__":
    sys.exit(main())

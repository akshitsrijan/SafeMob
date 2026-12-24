"""Command-line form of the Safemob tools, for agents without MCP support.

It calls the running MCP server, so both routes share the same tools, limits and history.
Set SAFEMOB_MCP_URL and MCP_TOKEN in the environment. Output is JSON.
Exit codes: 0 success, 1 the tool or connection failed, 2 wrong usage.
"""

import argparse
import asyncio
import json
import os
import sys
from typing import Any

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="safemob-tools", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    tools = parser.add_subparsers(dest="tool", required=True)
    p = tools.add_parser("list-hazards", help="list stored hazards")
    p.add_argument("--bbox", help="west,south,east,north; write --bbox=... when west is negative")
    p.add_argument("--since")
    p.add_argument("--severity")
    p.add_argument("--status")
    p.add_argument("--limit", type=int)
    p = tools.add_parser("get-hazard", help="one hazard with observations and report")
    p.add_argument("hazard_id")
    p = tools.add_parser("list-unreported-hazards", help="hazards without a report")
    p.add_argument("--limit", type=int)
    p = tools.add_parser("submit-report", help="store a report; you write only the summary")
    p.add_argument("hazard_id")
    p.add_argument("--summary", required=True, help="text, or - to read it from standard input")
    p.add_argument("--revise", action="store_true", default=None)
    p = tools.add_parser("get-device-status", help="one vehicle's status")
    p.add_argument("device_id")
    tools.add_parser("get-system-health", help="problems across the system")
    tools.add_parser("list-devices", help="all vehicles")
    p = tools.add_parser("get-device-track", help="stored positions of one vehicle, if routes are stored")
    p.add_argument("device_id")
    _period(p)
    p.add_argument("--limit", type=int)
    p = tools.add_parser("get-stats", help="counts for a period")
    _period(p)
    _test_data(p)
    p = tools.add_parser("get-model-performance", help="how the vision model performed in a period")
    _period(p)
    p.add_argument("--device-id")
    _test_data(p)
    p = tools.add_parser("list-summary-reports", help="stored summary reports, newest first")
    p.add_argument("--limit", type=int)
    p.add_argument("--before")
    p = tools.add_parser("submit-summary-report", help="store a report on a period; the server builds the facts")
    p.add_argument("--summary", help="text, or - to read it from standard input; leave out to let the server write it")
    _period(p)
    _test_data(p)
    return parser


def _period(p: argparse.ArgumentParser) -> None:
    p.add_argument("--since", help="ISO 8601 time; default 24 hours before --until")
    p.add_argument("--until", help="ISO 8601 time; default now")


def _test_data(p: argparse.ArgumentParser) -> None:
    p.add_argument("--include-test", action="store_true", default=None, help="also count mock and replay data")


async def _call(url: str, token: str, tool: str, arguments: dict[str, Any]) -> tuple[bool, Any]:
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx2.AsyncClient(headers=headers, timeout=120) as http:
        async with Client(streamable_http_client(url, http_client=http)) as client:
            result = await client.call_tool(tool, arguments)
    if result.is_error:
        return False, {"error": " ".join(getattr(c, "text", "") for c in result.content)}
    return True, result.structured_content


def _root_cause(error: BaseException) -> BaseException:
    while isinstance(error, BaseExceptionGroup):
        error = error.exceptions[0]
    return error


def main(argv: list[str] | None = None) -> int:
    arguments = {k: v for k, v in vars(_parser().parse_args(argv)).items() if v is not None}
    tool = arguments.pop("tool").replace("-", "_")
    if arguments.get("summary") == "-":
        arguments["summary"] = sys.stdin.read()
    token = os.environ.get("MCP_TOKEN", "")
    if not token:
        print("MCP_TOKEN is not set", file=sys.stderr)
        return 2
    url = os.environ.get("SAFEMOB_MCP_URL", "http://127.0.0.1:8090/mcp")
    try:
        ok, output = asyncio.run(_call(url, token, tool, arguments))
    except Exception as error:
        ok, output = False, {"error": f"MCP server not usable: {type(_root_cause(error)).__name__}"}
    print(json.dumps(output, indent=2))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

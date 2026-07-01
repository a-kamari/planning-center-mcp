#!/usr/bin/env python3
"""
Local smoke test for the Planning Center MCP server.

Connects to the server in-process via FastMCP's in-memory client, lists the
registered tools, and — if credentials are configured — exercises a couple of
read-only tools against the live API.

Usage:
    uv run python test_tools.py                 # list tools + auth status
    uv run python test_tools.py --live          # also call live tools (needs .env)
    uv run python test_tools.py --live --gender Female
"""
import argparse
import asyncio
import json

from fastmcp import Client

from planning_center_mcp.server import mcp
from planning_center_mcp.client import pc_client, PlanningCenterError


async def run(live: bool, gender: str) -> None:
    async with Client(mcp) as client:
        tools = await client.list_tools()
        print(f"Server exposes {len(tools)} tools:")
        for tool in tools:
            print(f"   - {tool.name}")

        print(f"\nCredentials configured: {pc_client.is_authenticated}")
        if not live:
            print("\nRun with --live to call the API (requires valid .env credentials).")
            return

        print(f"\nCalling list_people_by_gender(gender={gender!r})...")
        try:
            result = await client.call_tool("list_people_by_gender", {"gender": gender})
            data = getattr(result, "data", result)
            count = len(data) if isinstance(data, list) else "?"
            print(f"   -> {count} people returned.")
            # result.content holds the raw JSON text, which is always serializable
            # (result.data may contain typed objects that json.dumps can't handle).
            if getattr(result, "content", None):
                text = getattr(result.content[0], "text", "")
                if text:
                    print("   First page of results (truncated):")
                    print("   " + text[:600])
        except PlanningCenterError as exc:
            print(f"   API error {exc.status_code}: {exc}")
            if exc.detail:
                print(f"      detail: {json.dumps(exc.detail)[:500]}")
        except Exception as exc:  # noqa: BLE001 - surface anything else during testing
            print(f"   Unexpected error: {type(exc).__name__}: {exc}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Smoke test the Planning Center MCP server")
    parser.add_argument("--live", action="store_true", help="Call the live API (needs credentials)")
    parser.add_argument("--gender", default="Female", help="Gender to query in the live test")
    args = parser.parse_args()

    try:
        asyncio.run(run(args.live, args.gender))
    finally:
        asyncio.run(pc_client.close())


if __name__ == "__main__":
    main()

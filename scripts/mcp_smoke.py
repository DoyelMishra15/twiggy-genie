"""Independent MCP Streamable HTTP smoke test for a running Twiggy Genie deployment.

Usage:
  python scripts/mcp_smoke.py --base-url https://your-host.example
  python scripts/mcp_smoke.py --base-url https://your-host.example --token <existing-token>

By default it calls the required /api/eval/token endpoint and then uses the token
for an authenticated MCP tools/list + read-only view_cart call. It never orders.
"""
from __future__ import annotations

import argparse
import asyncio
import os

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

REQUIRED_TOOLS = {
    "search_restaurants", "get_menu", "add_to_cart", "view_cart",
    "preview_order", "place_order", "track_order", "cancel_order",
}


async def run(base_url: str, token: str | None, city: str) -> None:
    base = base_url.rstrip("/")
    async with httpx2.AsyncClient(timeout=httpx2.Timeout(30.0, read=300.0)) as http_client:
        if not token:
            response = await http_client.post(
                base + "/api/eval/token",
                json={"diet": "veg", "allergens": ["peanut"], "city": city, "budget": 500},
            )
            response.raise_for_status()
            token = response.json()["token"]
        http_client.headers["Authorization"] = f"Bearer {token}"
        endpoint = base + "/mcp"
        transport = streamable_http_client(endpoint, http_client=http_client)
        async with Client(transport) as client:
            listing = await client.list_tools()
            names = {tool.name for tool in listing.tools}
            missing = REQUIRED_TOOLS - names
            if missing:
                raise RuntimeError(f"MCP contract is missing tools: {', '.join(sorted(missing))}")
            result = await client.call_tool("view_cart", {})
            is_error = bool(getattr(result, "isError", False) or getattr(result, "is_error", False))
            if is_error:
                raise RuntimeError(f"Authenticated view_cart failed: {result}")
            print(f"Connected: {endpoint}")
            print("Required tools: all 8 listed")
            print("Bearer authentication + view_cart: passed (read-only)")


def main() -> None:
    parser = argparse.ArgumentParser(description="Smoke-test Twiggy Genie's remote MCP endpoint")
    parser.add_argument("--base-url", default=os.getenv("TWIGGY_BASE_URL", "http://localhost:8000"))
    parser.add_argument("--token", default=os.getenv("TWIGGY_TEST_TOKEN"))
    parser.add_argument("--city", default="Bengaluru", choices=["Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Chennai", "Pune"])
    args = parser.parse_args()
    asyncio.run(run(args.base_url, args.token, args.city))


if __name__ == "__main__":
    main()

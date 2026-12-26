"""Contract tests against the official MCP Python SDK v2.

The CI workflow installs requirements.txt (including mcp>=2.4,<3). The test
module skips only in lightweight environments that intentionally omit MCP.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

pytest.importorskip("mcp", reason="Install requirements.txt to run MCP contract tests")

from mcp import Client

from app.mcp_server import _user, mcp
from app.security import new_user

REQUIRED_TOOLS = {
    "search_restaurants", "get_menu", "add_to_cart", "view_cart",
    "preview_order", "place_order", "track_order", "cancel_order",
}


def test_mcp_client_lists_exact_contract_and_typed_schemas():
    async def scenario():
        async with Client(mcp) as client:
            result = await client.list_tools()
            tools = {tool.name: tool for tool in result.tools}
            assert set(tools) == REQUIRED_TOOLS
            for tool in tools.values():
                schema = tool.input_schema
                assert schema["type"] == "object"
                assert "ctx" not in schema.get("properties", {})
            assert "restaurant_id" in tools["get_menu"].input_schema["properties"]
            assert "dish_id" in tools["add_to_cart"].input_schema["properties"]
            assert "confirmation_id" in tools["place_order"].input_schema["properties"]
            assert "order_id" in tools["track_order"].input_schema["properties"]
    asyncio.run(scenario())


def test_mcp_bearer_header_resolves_the_correct_user():
    token, profile = new_user({"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500})
    ctx = SimpleNamespace(headers={"authorization": f"Bearer {token}"})
    assert _user(ctx)["id"] == profile["id"]
    assert _user(ctx)["allergens"] == ["peanut"]


def test_mcp_auth_fails_closed_without_or_with_invalid_bearer():
    with pytest.raises(ValueError, match="Bearer token required"):
        _user(SimpleNamespace(headers={}))
    with pytest.raises(ValueError, match="Invalid or expired"):
        _user(SimpleNamespace(headers={"Authorization": "Bearer definitely-not-a-token"}))

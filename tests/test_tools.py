"""The curated, tenant-scoped tools, end to end over HTTP.

Each test connects to the running server as a specific demo tenant's key and
asserts it sees only that tenant's data. Scope-gated tools are denied when the
caller lacks the scope.
"""

from __future__ import annotations

import json

import pytest

from fastmcp import Client
from fastmcp.client.transports.http import StreamableHttpTransport


async def _call(base_url, key, tool, args=None):
    transport = StreamableHttpTransport(
        base_url, headers={"Authorization": f"Bearer {key}"}
    )
    async with Client(transport) as client:
        return await client.call_tool(tool, args or {})


def _value(result):
    """Pull a Python value out of a CallToolResult (dict via data, list via text)."""
    if getattr(result, "data", None) is not None:
        return result.data
    content = getattr(result, "content", None) or []
    if content and hasattr(content[0], "text"):
        try:
            return json.loads(content[0].text)
        except (json.JSONDecodeError, TypeError):
            return content[0].text
    return None


async def test_whoami_returns_tenant(server_base_url, key_a):
    data = _value(await _call(server_base_url, key_a, "whoami"))
    assert data["tenant_id"] == "11111111-1111-1111-1111-111111111111"
    assert data["tenant_name"] == "Acme (demo A)"
    assert "query" in data["scopes"]


async def test_list_tables_only_tenant(server_base_url, key_a):
    tables = _value(await _call(server_base_url, key_a, "list_tables"))
    assert set(tables) == {"customers", "orders", "events"}
    assert all("." not in t for t in tables)


async def test_describe_table(server_base_url, key_a):
    cols = _value(await _call(server_base_url, key_a, "describe_table", {"table": "orders"}))
    names = [c["name"] for c in cols]
    assert "order_no" in names
    assert "amount" in names


async def test_query_rows_tenant_scoped(server_base_url, key_a):
    result = _value(await _call(server_base_url, key_a, "query_rows", {"table": "customers"}))
    assert result["row_count"] == 3
    assert any(r["name"] == "Northwind Traders" for r in result["rows"])
    assert not any(r["name"] == "Umbrella Co" for r in result["rows"])


async def test_query_rows_where_and_limit(server_base_url, key_a):
    result = _value(
        await _call(
            server_base_url,
            key_a,
            "query_rows",
            {"table": "orders", "where": "status = 'paid'", "order_by": "order_no", "limit": 2},
        )
    )
    assert result["row_count"] <= 2
    for row in result["rows"]:
        assert row["status"] == "paid"


async def test_get_stats(server_base_url, key_a):
    stats = _value(await _call(server_base_url, key_a, "get_stats", {"table": "orders"}))
    assert stats["table"] == "orders"
    assert stats["row_count"] == 3


async def test_run_readonly_sql_tenant_scoped(server_base_url, key_a):
    result = _value(
        await _call(
            server_base_url,
            key_a,
            "run_readonly_sql",
            {"sql": "SELECT order_no FROM orders ORDER BY order_no"},
        )
    )
    assert result["row_count"] == 3
    assert result["rows"][0]["order_no"] == "A-1"


async def test_run_readonly_sql_blocks_cross_tenant(server_base_url, key_a):
    result = _value(
        await _call(
            server_base_url,
            key_a,
            "run_readonly_sql",
            {"sql": "SELECT * FROM tenant_b.orders"},
        )
    )
    assert "error" in result and "tenant" in result["error"].lower()


async def test_run_readonly_sql_blocks_writes(server_base_url, key_a):
    result = _value(
        await _call(
            server_base_url,
            key_a,
            "run_readonly_sql",
            {"sql": "INSERT INTO orders (order_no) VALUES ('HACK')"},
        )
    )
    assert "error" in result


async def test_export_dataset_with_scope(server_base_url, key_b):
    result = _value(await _call(server_base_url, key_b, "export_dataset", {"table": "customers"}))
    assert "error" not in result
    assert "content" in result
    assert "Initech" in result["content"]


@pytest.fixture
def query_only_key(admin_dsn):
    """Create a key with only the `query` scope (no sql/export) and return it."""
    import asyncio

    import asyncpg

    from server.registry import generate_api_key, key_hash, key_display

    raw = generate_api_key()

    async def _make() -> str:
        conn = await asyncpg.connect(dsn=admin_dsn)
        try:
            await conn.execute(
                 "INSERT INTO mcp.mcp_api_keys "
                 "(tenant_id, key_hash, prefix, scopes, label) "
                 "VALUES ($1, $2, $3, $4, $5)",
                "11111111-1111-1111-1111-111111111111",
                key_hash(raw),
                key_display(raw),
                 ["query"],
                 "query-only-test",
             )
        finally:
            await conn.close()
        return raw

    return asyncio.run(_make())


async def test_export_dataset_denied_without_scope(server_base_url, query_only_key):
    result = _value(
        await _call(
            server_base_url,
            query_only_key,
             "export_dataset",
             {"table": "customers"},
         )
    )
    assert "error" in result and "scope" in result["error"].lower()


async def test_run_readonly_sql_denied_without_scope(server_base_url, query_only_key):
    result = _value(
        await _call(
            server_base_url,
            query_only_key,
             "run_readonly_sql",
             {"sql": "SELECT 1"},
         )
     )
    assert "error" in result and "scope" in result["error"].lower()

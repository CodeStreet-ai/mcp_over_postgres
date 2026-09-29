"""Interactive UI tools (FastMCP "Apps" / Prefab), end to end over HTTP.

Each UI tool returns a Prefab app as the result's ``data``/``structured_content``
(the ``$prefab`` envelope a host renders in-conversation) *plus* a text summary for
the model. We assert the envelope is present and that the data it carries is the
caller's own — i.e. the UI layer respects tenant isolation just like the plain
tools.
"""

from __future__ import annotations

import json

from fastmcp import Client
from fastmcp.client.transports.http import StreamableHttpTransport

TENANT_A = "11111111-1111-1111-1111-111111111111"
TENANT_B = "22222222-2222-2222-2222-222222222222"


async def _call(base_url, key, tool, args=None):
    transport = StreamableHttpTransport(
        base_url, headers={"Authorization": f"Bearer {key}"}
    )
    async with Client(transport) as client:
        return await client.call_tool(tool, args or {})


def _prefab(result):
    """Return the raw Prefab view tree carried by an app result, or None."""
    data = getattr(result, "data", None)
    if isinstance(data, dict) and "$prefab" in data:
        return data["view"]
    return None


def _summary(result):
    for part in getattr(result, "content", None) or []:
        if getattr(part, "text", None):
            return part.text
    return None


async def test_explore_table_renders_prefab(server_base_url, key_a):
    result = await _call(server_base_url, key_a, "explore_table", {"table": "customers"})
    view = _prefab(result)
    assert view is not None, "explore_table did not return a Prefab UI"
    # The view tree is JSON-serialisable (it will live inside the MCP result).
    blob = json.dumps(view)
    assert "DataTable" in blob
    # A text summary is provided for the model alongside the UI.
    assert _summary(result) and "customers" in _summary(result).lower()


async def test_explore_table_is_tenant_scoped(server_base_url, key_a, key_b):
    a = await _call(server_base_url, key_a, "explore_table", {"table": "customers"})
    b = await _call(server_base_url, key_b, "explore_table", {"table": "customers"})

    a_blob = json.dumps(_prefab(a))
    b_blob = json.dumps(_prefab(b))

    # Tenant A's rows appear only in A's UI and never leak into B's.
    assert "Northwind" in a_blob
    assert "Umbrella" not in a_blob
    # Tenant B sees its own data and never A's.
    assert "Initech" in b_blob
    assert "Northwind" not in b_blob


async def test_dashboard_renders_prefab(server_base_url, key_a):
    result = await _call(server_base_url, key_a, "dashboard")
    view = _prefab(result)
    assert view is not None, "dashboard did not return a Prefab UI"
    blob = json.dumps(view)
    # KPIs come from the tenant's own per-table row counts.
    assert "DataTable" in blob and "BarChart" in blob


async def test_visualize_blocks_cross_tenant(server_base_url, key_a):
    # visualize reuses the guarded SQL path, so a cross-tenant reference is
    # rejected and never rendered.
    result = await _call(
        server_base_url,
        key_a,
        "visualize",
        {"sql": "SELECT * FROM tenant_b.orders"},
    )
    assert _prefab(result) is None
    data = getattr(result, "data", None)
    assert isinstance(data, dict) and "error" in data
    assert "tenant" in data["error"].lower()

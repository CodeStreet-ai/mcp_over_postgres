"""Customer quickstart: connect a FastMCP client to the server with an API key.

Usage:
    uv run python client/quickstart.py

Reads DEMO_API_KEY_A / DEMO_API_KEY_B (and BASE_URL) from .env, written by
`uv run python db/migrate.py`, so the demo is runnable with zero manual setup.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

from fastmcp import Client
from fastmcp.client.transports.http import StreamableHttpTransport

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from server.config import Settings, get_settings

_settings = Settings()


def _load_env_file() -> None:
    path = Path(__file__).resolve().parent.parent / ".env"
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, _, value = line.partition("=")
        os.environ.setdefault(name.strip(), value.strip().strip('"'))


_load_env_file()


def _result(result):
    """Pull the Python value out of a CallToolResult.

    Dict/str return values come through as ``structured_content``/``data``; list
    return values arrive as JSON text in ``content``. Either way, prefer the
    structured value, then fall back to parsing the first text part.
    """
    if getattr(result, "data", None) is not None:
        return result.data
    content = getattr(result, "content", None) or []
    if content and hasattr(content[0], "text"):
        text = content[0].text
        try:
            return json.loads(text)
        except (json.JSONDecodeError, TypeError):
            return text
    return result


async def _demo_tenant(label: str, key: str, base_url: str) -> None:
    print(f"\n=== {label} (key {key[:12]}…) ===")
    transport = StreamableHttpTransport(
        f"{base_url}/mcp",
        headers={"Authorization": f"Bearer {key}"},
      )
    async with Client(transport) as client:
        me = await client.call_tool("whoami", {})
        print("whoami:", _result(me))

        tables = await client.call_tool("list_tables", {})
        print("tables:", _result(tables))

        orders = await client.call_tool(
             "run_readonly_sql",
             {"sql": "SELECT order_no, amount, status FROM orders ORDER BY order_no"},
         )
        print("orders:", _result(orders))


async def main() -> None:
    settings = get_settings()
    base_url = os.environ.get("BASE_URL", settings.base_url)
    key_a = os.environ.get("DEMO_API_KEY_A")
    key_b = os.environ.get("DEMO_API_KEY_B")

    if not key_a or not key_b:
        raise SystemExit(
            "DEMO_API_KEY_A / DEMO_API_KEY_B not set. Run `uv run python db/migrate.py` "
            "first (it writes them to .env)."
        )

    print(f"Connecting to {base_url}/mcp")
    await _demo_tenant("demo-a (Acme)", key_a, base_url)
    await _demo_tenant("demo-b (Globex)", key_b, base_url)

    print("\n=== negative: bad key is rejected ===")
    try:
        transport = StreamableHttpTransport(
            f"{base_url}/mcp",
            headers={"Authorization": "Bearer amcp_not_a_real_key"},
           )
        async with Client(transport) as client:
            await client.call_tool("whoami", {})
        print("FAIL: bad key was accepted")
    except Exception as exc:   # noqa: BLE001
        print(f"OK bad key rejected: {type(exc).__name__}")


if __name__ == "__main__":
    asyncio.run(main())

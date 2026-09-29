# Connecting your AI to the MCP-over-PostgreSQL server

This is the page we hand to a customer. It shows how their AI agent (Claude
Desktop, Cursor, an internal agent, a Python app, or `fastmcp-remote`) connects
to **our** MCP server and queries **their** data.

## What you (the customer) receive from us

1. The MCP **URL** — e.g. `https://mcp.our-host.example/mcp`.
2. Your **API key**, shown once at issuance. We store only its SHA-256 hash,
   never the raw key. Treat it like a password.
3. Your **scopes** — usually just `query`; `sql` and `export` are opt-in.
4. The **tools list** below, generated from the running server.

Every request carries your key as a bearer token; the key *is* your identity. It
scopes **all** of your queries to your own data. You can never see another
customer's data, and you can never write.

## Available tools

Read-only, tenant-scoped. The tenant comes from your key, never from a parameter.

| Tool | Args | What it does |
|---|---|---|
| `whoami` | — | Your tenant + scopes (a self-check). |
| `list_tables` | — | Tables in your data namespace. |
| `describe_table` | `table` | Columns/types of one table. |
| `query_rows` | `table`, `limit=100`, `where?`, `order_by?` | Safe SELECT of one of your tables. |
| `get_stats` | `table` | count / min / max / avg over one table. |
| `run_readonly_sql` | `sql`, `limit=100` | **requires `sql` scope.** One guarded read-only SELECT/EXPLAIN/SHOW/WITH. |
| `export_dataset` | `table`, `fmt='csv'`, `limit=1000` | **requires `export` scope.** Capped CSV/JSON of one table. |
| `explore_table` | `table`, `limit=100` | **Renders a UI.** A searchable, sortable table of one table. |
| `dashboard` | — | **Renders a UI.** KPI cards + a chart + an overview of your data. |
| `visualize` | `sql`, `limit=100` | **requires `sql` scope. Renders a UI.** A guarded SELECT as a chart/table. |

## Interactive UIs

`explore_table`, `dashboard`, and `visualize` don't return JSON — they return an
**interactive UI** rendered *inside your conversation* by an MCP host that supports
[MCP Apps](https://modelcontextprotocol.io/docs/extensions/apps) (built on
[Prefab](https://prefab.prefect.io)): a table you can sort and search, a chart with
tooltips, a dashboard of KPI cards. No server round-trips as you interact.

Each still returns a short text summary alongside the UI, so your model can reason
about the numbers even while the user explores the visual. The UIs are a
presentation layer over the same tenant-scoped, read-only, guarded queries — they
can never see or write another tenant's data.

To preview an app without an MCP host:

```bash
fastmcp dev apps server.server   # open http://localhost:8080, pick a tool
```

In code, the UI arrives as the result's `data`/`structured_content` under a
`$prefab` envelope:

```python
result = await client.call_tool("dashboard", {})
print(result.data["$prefab"]["version"])   # the UI the host renders
print(result.content[0].text)              # the text summary for the model
```

## 1. MCP JSON config (Claude Desktop / Cursor / any MCP host)

Streamable HTTP, recommended for networked use:

```json
{
  "mcpServers": {
    "our-data": {
      "url": "https://mcp.our-host.example/mcp",
      "headers": { "Authorization": "Bearer <CUSTOMER_API_KEY>" }
    }
  }
}
```

## 2. Python (FastMCP client)

```python
from fastmcp import Client
from fastmcp.client.transports.http import StreamableHttpTransport

transport = StreamableHttpTransport(
    "https://mcp.our-host.example/mcp",
    headers={"Authorization": "Bearer <CUSTOMER_API_KEY>"},
)

async with Client(transport) as c:
    print(await c.call_tool("list_tables", {}))
    print(await c.call_tool("run_readonly_sql", {"sql": "SELECT * FROM orders LIMIT 5"}))
```

## 3. stdio / non-HTTP hosts — bridge via `fastmcp-remote`

If your host only speaks stdio MCP (Claude Desktop's original transport), bridge
to our HTTP endpoint with `fastmcp-remote` (shipped with FastMCP):

```json
{
  "mcpServers": {
    "our-data": {
      "command": "fastmcp",
      "args": [
        "remote",
        "https://mcp.our-host.example/mcp",
        "--auth-header", "Authorization: Bearer <CUSTOMER_API_KEY>"
      ]
    }
  }
}
```

## Client requirements we mandate

- **Every** request must carry `Authorization: Bearer <key>`. Missing or invalid
  → `401` with a `WWW-Authenticate` hint; FastMCP also serves the OAuth-style
  discovery endpoints for any provider you migrate to later.
- Do **not** forward other credentials to us. We never echo your key back.

## What's enforced on the query side

- **Read-only:** the surface is query-only. Writes, DDL, DCL, stacked queries,
  and dangerous functions are rejected by an SQL guard — and, defense in depth,
  by your read-only Postgres role + row-level security, so nothing can ever write.
- **Tenant-isolated:** bare table names resolve to *your* schema only. A
  cross-tenant reference (e.g. `other_tenant.orders`) is rejected, and the
  database role blocks it too.
- **Capped:** `limit` defaults to 100, max 1000; statements time out at 5s.

## Migrating to SSO (future)

Today we issue a static API key. Later this can become a JWT/OAuth bearer token
from your own IdP (Keycloak, Auth0, Entra); the query layer is token-agnostic.
Contact us to enable it.

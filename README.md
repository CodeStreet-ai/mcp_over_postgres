# mcp-over-postgres

A production-grade [FastMCP](https://github.com/jlowin/fastmcp) server that lets
each of **our customers'** AI agents query **their** data that we hold in
PostgreSQL. Each customer's client authenticates with its own API key, and every
query is confined to that customer's data through a dedicated **read-only
Postgres role + per-tenant schema + row-level security** (defense in depth).

See [`SPEC.md`](SPEC.md) for the full design and [`docs/CLIENTS.md`](docs/CLIENTS.md)
for what a customer does to connect.

## How it works

```
customer AI  ──HTTPS Bearer <api_key>──►  FastMCP server  ──►  PostgreSQL
                                           │
  1. streamable-http transport             1. control plane: mcp_tenants /
  2. async TokenVerifier looks up the       mcp_api_keys / mcp_audit
     key by sha256 -> (tenant, role, scope) 2. connect AS the service role,
  3. per request: SET LOCAL ROLE -> the       then SET LOCAL ROLE into the
     tenant's read-only role +                tenant's read-only role,
     SET LOCAL search_path = tenant schema    SET LOCAL search_path to its schema,
  4. run the guarded, capped, timed-out        run the guarded query, ROLLBACK
     read-only query; ROLLBACK
```

Two independent layers make cross-tenant reads and writes *impossible*:

- **SQL guard** (`server/guards.py`) — `sqlglot` rejects anything that is not a
  single read-only `SELECT` / `WITH…SELECT` / `EXPLAIN` / `SHOW`; blocks writes,
  DDL, stacked queries, `SET`, and dangerous functions; and rejects cross-schema
  references. It is fail-closed.
- **Database role + schema + RLS** — the read-only role can reach *only* its own
  schema and can never write, regardless of what SQL the guard let through.

## Layout

```
db/      0001_control_plane.sql  0002_isolation.sql  0003_seed.sql  migrate.py
server/  config.py  pool.py  registry.py  guards.py  auth.py  db.py  ui.py  server.py
client/  quickstart.py
tests/   test_guards.py  test_auth.py  test_isolation.py  test_tools.py  test_ui.py
docs/    CLIENTS.md
```

## Setup

Requires a local PostgreSQL on `localhost:5432` (the demo uses it directly; no
external services). Managed with [uv](https://docs.astral.sh/uv/).

```bash
uv sync
```

Copy the env template and fill in your admin user:

```bash
cp .env.example .env
# edit .env: set PG_ADMIN_USER to a local superuser that peer/trust auth accepts.
```

## Migrate + seed

Creates the database, the `mcp` control-plane schema, the per-tenant read-only
roles / schemas / RLS, the demo data, and one demo API key per tenant (keys are
written to `.env` as `DEMO_API_KEY_A` / `DEMO_API_KEY_B`). Idempotent — re-run
freely.

```bash
uv run python db/migrate.py
```

## Run the server

Either the ASGI app under uvicorn, or FastMCP's own runner:

```bash
uv run uvicorn server.server:asgi_app --host 0.0.0.0 --port 8000   # MCP at /mcp
# or
uv run fastmcp run server.server:app
```

## Try it

Connect with a demo key and watch tenant A see only A's data and tenant B see
only B's:

```bash
uv run python client/quickstart.py
```

Or point a real MCP host at it — see [`docs/CLIENTS.md`](docs/CLIENTS.md).

## Test

The guard unit tests need no database; the rest use the local Postgres from the
setup above.

```bash
uv run pytest
```

## Scopes

| Scope   | Grants                          | Notes            |
|---------|---------------------------------|------------------|
| `query` | all curated read tools + UI tools | default, required |
| `sql`    | `run_readonly_sql`, `visualize`    | opt-in, audited  |
| `export`| `export_dataset` (capped CSV/JSON) | opt-in, audited  |

## Interactive UI

Three tools return an **interactive UI** (rendered in-conversation by MCP-Apps
hosts, built on [Prefab](https://prefab.prefect.io)) instead of JSON:

- `explore_table` — a searchable, sortable table of one of the tenant's tables.
- `dashboard` — KPI cards + a chart + a per-table overview.
- `visualize` (**`sql` scope**) — a guarded, read-only SELECT rendered as a chart
  or table.

These are a presentation layer over the same tenant-scoped, read-only, guarded
queries, so isolation is unchanged. Each also returns a short text summary for the
model. Preview one without an MCP host:

```bash
fastmcp dev apps server.server     # open http://localhost:8080
```

## Future

`TenantKeyTokenVerifier` is a drop-in swap for a `JWTVerifier`
(see `SPEC.md` §11); the query layer is token-agnostic and only needs the
`tenant_id` / `role_name` / `schema_name` claims.

# MCP-over-PostgreSQL — Specification (for review)

> Status: **DRAFT — pending your approval before implementation.**
> Scope: A production-grade **FastMCP (4.0.10) server** that lets *our customers'*
> AI agents query *their* data that we hold in **PostgreSQL**. Each customer's MCP
> client authenticates with its own credential, and every query is confined to that
> customer's data through a dedicated, read-only Postgres role plus row-level
> security (defense-in-depth).

---

## 1. Background / Domain

We operate a service where **customers trust us with their data**, and we store it in
a PostgreSQL database we control. Each customer now wants **their own AI agent**
(e.g. a team using Claude, Cursor, an internal agent, or `fastmcp-remote`) to ask
questions about *their* data — without ever seeing another customer's data and without
writing to the database.

This project builds a **Model Context Protocol (MCP)** server over that PostgreSQL
database. The MCP server is the single, authenticated gateway between customers' AI
clients and the database.

**Two roles in play:**
- **Resource owner / operator (us):** runs the server, owns the database, issues a
  customer identity + credential + a read-only DB role.
- **MCP client (authN/authZ subject):** a customer's AI agent. It identifies *which
  customer* it is, and that identity scopes *all* of its queries.

**Hard requirements:**
1. **Authentication** — every request must carry a valid customer credential.
2. **Tenant isolation** — customer A can never read customer B's data, not even by
   writing SQL that references B's rows/tables.
3. **Read-only by default** — the surface is query-only; no DDL, no writes, no
   destructive statements.
4. **Latest FastMCP** — built on `fastmcp==4.0.10` (current release).
5. **Runnable & testable** — local PostgreSQL with a demo schema + seed, two demo
   tenants, zero external services.

---

## 2. Architecture (summary)

```
                ┌────────────────────────────────────────────┐
  Customer AI        │            FastMCP server (this)        │
  (Claude / Cursor / │                                          │
  fastmcp-remote /    │  1. HTTP transport (streamable-http)    │
  Python client) ─────┤  2. Auth: per-customer API key verifier │  HTTPS  Bearer  <api_key>
                      │  3. Resolve key -> (tenant_id, role,    │
                      │     scopes) via control-plane registry  │
                      │  4. Open a connection AS that tenant's  │  ──┐  (read-only role)
                      │     read-only role, run guarded query   │    │
                      │  5. Return rows (capped) to the client  │  ──┘
                      └──────────────────────────────────────────┘
                                     │
                                     ▼
                      ┌──────────────────────────────────────────┐
                      │         PostgreSQL (one database)          │
                      │  control-plane tables:                     │
                      │     mcp_tenants, mcp_api_keys, mcp_audit    │
                      │  per-tenant read-only roles + GRANTs/RLS   │
                      │  tenant data namespaces (schemata)          │
                      └──────────────────────────────────────────┘
```

**Auth model (chosen):** *Per-customer API key + DB tenant scoping.*
- Each customer has one or more **API keys**. The key is the bearer token.
- The key maps to a **tenant** (the customer) and a set of **scopes**.
- The tenant maps to a **dedicated read-only Postgres role** and a **namespace**
  (schema) holding its data. At query time the server connects **as that role**
  and runs the query inside that schema. No shared "super" role ever sees cross-
  tenant rows in a single session.
- We deliberately keep the token self-contained and stateless, so **no user→token
  store is needed on the MCP side** — a valid key *is* the identity; the control-
  plane registry maps key → tenant. (A JWT/OAuth variant is a documented drop-in
  upgrade; see §11.)

---

## 3. Decisions (confirmed up front)

| Decision | Choice | Reason |
|---|---|---|
| Auth model | Per-customer **API key** (bearer) | No external IdP required now; swappable to JWT/OAuth later (§11) |
| Tenant isolation | **Dedicated read-only Postgres role per tenant** | Strongest isolation; a code bug in a query can't bypass the DB |
| Tool surface | **Curated typed tools + one guarded SQL tool** | Typed = safe/discoverable; guarded SQL = flexibility for the AI |
| Write protection | DB-level read-only role + SQL parser gate | Defense in depth (both layers) |
| Demo/test data | **Local Postgres + schema + seed, 2 demo tenants** | Fully runnable, no live customer data |
| Python mgmt | **uv** (project + run), **asyncpg** for the pool, **sqlglot** to parse/gate SQL | Matches house style (`invoicing_agent`) |
| FastMCP | **4.0.10 pinned** | "Latest" + reproducible (FastMCP breaks across minors) |

---

## 4. Data model

We use **per-tenant schemas** (Postgres *schemata*) as the primary isolation
boundary, plus **per-tenant read-only roles** and **RLS** as defence in depth.

### 4.1 Control-plane (single, app-wide schema `mcp`)

```
mcp.mcp_tenants
  tenant_id          uuid PK            -- customer identity
  name               text not null
  role_name          text not null unique  -- pg role that connects as this tenant
  schema_name        text not null unique  -- pg schema holding this tenant's data
  status             text not null         -- 'active' | 'suspended'
  default_scope      text[] not null        -- ['query'] (reserved: 'sql','export')
  created_at         timestamptz

mcp.mcp_api_keys
  id               uuid PK
  tenant_id        uuid not null references mcp.mcp_tenants(tenant_id)
  key_hash         text not null unique       -- sha256(api_key); raw key never stored
  prefix           text                       -- e.g. 'amcp_ac1f…' for display only
  scopes           text[] not null           -- subset of allowed scopes
  label            text                       -- human note ("billing agent")
  last_used_at     timestamptz
  expires_at       timestamptz               -- nullable = no expiry
  disabled         bool not null default false
  created_at       timestamptz

mcp.mcp_audit
  id             bigserial PK
  at             timestamptz default now()
  tenant_id      uuid
  client_id      text          -- mcp client / key label
  tool           text          -- which tool / 'run_readonly_sql'
  detail         jsonb         -- {sql, rows_returned, ms, client_ip, …}
  ok             bool
  error          text
```

> The raw API key is **never** persisted. We store `sha256(key)` and a short
> display `prefix`. Lookup is by hash.

### 4.2 Tenant data (example `tenant_a` schema)

A realistic B2B "services" dataset so the AI has something to answer. (The two demo
tenants share this *shape* but have distinct rows per tenant.)

```
tenant_a.customers
  id, name, industry, country, mrr, plan, active
tenant_a.orders
  id, customer_id fk, order_no, created_at, amount, currency, status
tenant_a.events
  id, customer_id fk, kind, payload jsonb, ts
```

### 4.3 Per-tenant read-only role + grants

For each tenant we create:

```sql
CREATE ROLE tenant_a_reader NOLOGIN NOINHERIT INROLE mcp_readers;
-- connect via: SET ROLE tenant_a_reader  (after connecting as the service role)
GRANT CONNECT ON DATABASE mcp_demo TO tenant_a_reader;
GRANT USAGE ON SCHEMA tenant_a TO tenant_a_reader;
GRANT SELECT ON ALL TABLES IN SCHEMA tenant_a TO tenant_a_reader;
ALTER DEFAULT PRIVILEGES IN SCHEMA tenant_a GRANT SELECT ON TABLES TO tenant_a_reader;
REVOKE CREATE ON SCHEMA tenant_a FROM tenant_a_reader;      -- no DDL
-- RLS as a second barrier:
ALTER TABLE tenant_a.orders ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_a_orders_self ON tenant_a.orders
  USING (true)   -- rows already live only in this tenant's schema; RLS is belt-and-braces
  WITH CHECK (true);
```

- **`NOLOGIN`** role is only usable via `SET ROLE` from a controlled **service
  role** that the pool connects with (it cannot be used to log in directly).
- The role is **read-only**: SELECT grants only, no CREATE/INSERT/UPDATE/DELETE,
  and `default transaction read only` is set on the pool for that role.
- **RLS** is enabled so even a logic error in our SQL can't return another
  tenant's rows; it's the safety net behind the schema boundary.

---

## 5. Authentication (FastMCP 4)

Transport: **Streamable HTTP** (`mcp.http_app()` / `mcp.run(transport="http")`),
`Authorization: Bearer <api_key>`. STDIO is not used for the networked server
(local runs use the same code, auth off, for tests only).

### 5.1 Verifier

A subclass of FastMCP's `TokenVerifier` (DB-backed) — async, so it can look the key
up in `mcp.mcp_api_keys`:

```python
class TenantKeyTokenVerifier(TokenVerifier):
    async def verify_token(self, token: str) -> AccessToken | None:
        rec = await key_registry.resolve_by_key(token)   # sha256 lookup
        if not rec or rec.disabled or rec.expires_at and rec.expires_at < now():
            return None
        await key_registry.touch(rec)                    # last_used_at
        return AccessToken(
            token=token,
            client_id=rec.tenant_id,          # <- who the caller is
            scopes=rec.scopes,
            subject=rec.tenant_id,
            claims={
                "tenant_id":   rec.tenant_id,
                "role_name":   rec.role_name,    # the read-only pg role
                "schema_name": rec.schema_name,
                "label":       rec.label,
                "scopes":      rec.scopes,
            },
        )
```

`FastMCP("…", auth=verifier, lifespan=db_lifespan)` wires it in; per-request the
caller becomes available to tools via `get_access_token()` → `AccessToken`.
(`claims` carries `tenant_id/role_name/schema_name` for the query layer.)

### 5.2 Scopes

| Scope | Grants | Notes |
|---|---|---|
| `query` | all curated read tools | default; always required |
| `sql` | the guarded `run_readonly_sql` tool | opt-in, audited |
| `export` | `export_dataset` (download a capped CSV/JSON of one table) | opt-in, audited |

`query` is **required** for any connection. Missing a scope = the tool is hidden /
the call is denied (FastMCP `required_scopes` + per-tool scope checks).

### 5.3 Session binding

On streamable HTTP, each session is bound to the credential that created it; a
different key for the same `Mcp-Session-Id` is rejected. Keys are stateless so no
session store is required.

---

## 6. Tools exposed to the AI client

All tools are **read-only** and **tenant-scoped** (the tenant comes from the
authenticated token, never from a parameter).

### 6.1 Curated (safe, typed)

| Tool | Signature | Purpose |
|---|---|---|
| `list_tables` | `() -> list[str]` | Tables/views visible to this tenant |
| `describe_table` | `(table: str) -> list[Column]` | Columns/types for a table |
| `query_rows` | `(table: str, limit: int=100, where: str\|None, order_by: str\|None) -> rows` | Safe SELECT of one tenant table (where is a small, validated expression) |
| `get_stats` | `(table: str) -> dict` | count / min / max / avg over a single table |
| `whoami` | `() -> dict` | tenant name + scopes (self-check for the AI) |
| `export_dataset` | `(table, format='csv', limit=1000) -> content` | *requires `export`* |

Identifier names (`table`, `where` fields, `order_by`) are **validated against the
schema's catalog** and quoted via `sqlglot` — never string-concatenated.

### 6.2 Guarded SQL (advanced, opt-in) — `run_readonly_sql`

This is the "the AI can query however it wants" surface, **guarded hard**:

```python
@mcp.tool
async def run_readonly_sql(sql: str, limit: int = 100, token=CurrentAccessToken()) -> dict:
    """Run ONE read-only SELECT/EXPLAIN/SHOW/WITH against this tenant's data."""
    guarded = guard_sql(sql)                 # see §6.3
    return await run_in_tenant(token, guarded)   # §7
```

### 6.3 SQL guard (`sqlglot`), fail-closed

1. Parse with `sqlglot.parse(sql, read="postgres")`.
2. Reject unless **every** statement is a **single** read statement:
   only `SELECT`, `WITH` (CTE) leading to `SELECT`, `EXPLAIN`, or `SHOW`.
   Reject `INSERT/UPDATE/DELETE/CREATE/DROP/ALTER/TRUNCATE/GRANT/CALL/DO/…` and any
   multi-statement / stacked queries.
3. Reject writes via CTEs: a `WITH … ` whose final statement is not `SELECT` fails.
4. **No `SET` / `COPY` / `DO` / functions with side effects** (`pg_…` DDL,
   `lo_*`, `dblink`, etc.) — block an allow/denylist of dangerous objects.
5. **Force the search_path** to the tenant schema only:
   `SET LOCAL search_path = tenant_a, pg_catalog` so a bare `orders` always means
   *this* tenant's table; cross-tenant references require an explicitly
   qualified `other_schema.x`, which the guard rejects unless that schema is the
   tenant's own.
6. **Statement timeout + result cap:** wrap execution with
   `statement_timeout` (e.g. 5s) and clamp `limit` (default 100, max 1000).
7. Wrap the whole thing in a **read-only transaction** as the tenant's role, then
   **ROLLBACK** (no commit is ever possible).
8. **Reject** if `guarded` parse fails for any reason — fail closed, never partial.

> Design intent: the guard makes accidental cross-tenant / write access nearly
> impossible; the **read-only role + schema + RLS** make it *impossible* even if a
> bug slips through. Two independent layers.

---

## 7. Query execution / connection model

A single **asyncpg pool** connected as a privileged **service role**
(`mcp_service`). Per request:

```
BEGIN;
SET LOCAL ROLE {tenant.role_name};        -- become the tenant's read-only role
SET LOCAL search_path = {tenant.schema_name}, pg_catalog;
SET LOCAL statement_timeout = '5s';
<run the guarded statement(s)>
ROLLBACK;                                  -- always; read-only, never commit
```

- The service role owns a pool; per-request we `SET LOCAL ROLE` into the tenant
  role so the session's authorisation is the tenant's *read-only* role.
- Because the role is read-only and the txn is rolled back, **nothing can be
  written** at the DB level regardless of SQL.
- Connection acquisition is per-request async; pool is sized by config.

---

## 8. Repo layout

```
mcp_over_postgres/
  SPEC.md                README.md        .env.example    .gitignore
  pyproject.toml         .python-version   uv.lock
  db/
    0001_control_plane.sql      -- mcp schema: mcp_tenants, mcp_api_keys, mcp_audit
    0002_tenant_isolation.sql   -- roles, grants, RLS for tenant_a / tenant_b
    0003_seed.sql               -- demo rows for the two tenants
    migrate.py                  -- idempotent applier (control-plane + isolation)
  server/
    __init__.py
    config.py                   -- pydantic-settings (env-driven)
    db.py                       -- asyncpg pool + tenant query executor (§7)
    guards.py                   -- sqlglot SQL guard (§6.3)
    auth.py                     -- TenantKeyTokenVerifier + key registry
    registry.py                 -- key<->tenant lookups, hash, create/list/revoke
    server.py                   -- FastMCP app: tools (§6) + lifespan + app()
  client/
    quickstart.py               -- FastMCP Python client example (bearer auth)
  tests/
    test_guards.py              -- sql guard: rejects writes/CROSS-TENANT/DDL, allows SELECT
    test_isolation.py           -- (needs pg) tenant A never sees tenant B
    test_auth.py                -- bad/expired/disabled key rejected; good key works
    test_tools.py               -- curated tools return tenant-scoped rows
  docs/
    CLIENTS.md                  -- how customers connect their AI to this MCP server
```

Run surface:
- Server: `uv run uvicorn server.server:app --host 0.0.0.0 --port 8000`
  (MCP at `http://localhost:8000/mcp`) **or** `uv run fastmcp run server.server:app`.
- Migrate/seed: `uv run python db/migrate.py`.
- Client: `uv run python client/quickstart.py` and the snippet in `docs/CLIENTS.md`.

---

## 9. Client setup (for customers' AI) — `docs/CLIENTS.md`

### 9.1 MCP JSON config (Claude Desktop / Cursor / any MCP host)

**Streamable HTTP (recommended, networked):**
```json
{
  "mcpServers": {
    "our-data": {
      "url": "https://mcp.<our-host>/mcp",
      "headers": { "Authorization": "Bearer <CUSTOMER_API_KEY>" }
    }
  }
}
```

**Python (FastMCP client):**
```python
from fastmcp import Client
async with Client("https://mcp.<our-host>/mcp", auth="<CUSTOMER_API_KEY>") as c:
    print(await c.call_tool("list_tables", {}))
    print(await c.call_tool("run_readonly_sql", {"sql": "SELECT * FROM orders LIMIT 5"}))
```

**stdio / non-HTTP hosts** — bridge via `fastmcp-remote` (FastMCP ships it):
```json
{ "mcpServers": { "our-data": {
  "command": "fastmcp",
  "args": ["remote", "https://mcp.<our-host>/mcp",
           "--auth-header", "Authorization: Bearer <CUSTOMER_API_KEY>"] } } }
```

### 9.2 What the customer receives from us
- The MCP **URL** + their **API key** (shown once at issuance; we store only its hash).
- Their **scopes** (usually just `query`; `sql`/`export` by request).
- A short "available tools" list generated from this server.
- Optional **JWKS/JWT** path later (§11) so they can use SSO-issued tokens instead of
  a static key.

### 9.3 Client-side auth requirements (what we mandate)
- Every request carries `Authorization: Bearer <key>`; missing/invalid → `401` with
  `WWW-Authenticate` + an OAuth-ish `resource_metadata` hint (FastMCP provides the
  discovery endpoints for any auth provider).
- Clients must not forward other credentials to us; we never echo the key back.

---

## 10. Verification plan (end-to-end)

Local Postgres (already running on :5432); migrate + seed; run the server; drive it
from a Python client and from the FastMCP CLI.

1. `uv run python db/migrate.py` → control plane + tenant roles/RLS + seed.
2. `uv run uvicorn server.server:app` (auth on).
3. **Auth tests** (`test_auth.py`):
   - no key / wrong key / expired / disabled → `401`/rejected.
   - a good `query`-scoped key → `whoami` returns the tenant.
4. **Isolation** (`test_isolation.py`, against pg):
   - tenant_a key → `list_tables` shows only `tenant_a.*`; `run_readonly_sql`
     referencing `tenant_b.orders` is **rejected** by the guard; even a raw
     cross-schema SELECT is blocked by grants/RLS.
5. **Guard** (`test_guards.py`, unit, no pg):
   - allow: `SELECT`, `WITH x AS (…) SELECT`, `EXPLAIN`, `SHOW`.
   - reject: `INSERT/UPDATE/DELETE/DROP/CREATE/ALTER/TRUNCATE/GRANT/DO/CALL/COPY`,
     multi-statement (`SELECT 1; DROP TABLE x`), `SET ROLE`, functions like `dblink`.
6. **Tools** (`test_tools.py`):
   - `list_tables`, `describe_table`, `query_rows`, `get_stats`, `run_readonly_sql`
     return **only** the caller's tenant rows; `export_dataset` denied without
     `export` scope.
7. **Manual smoke** from `client/quickstart.py`: connect with key A → sees A's data;
   connect with key B → sees B's data; B can't reach A.
8. `uv run pytest` green.

---

## 11. Future / upgrade paths (documented, not built now)

- **JWT / OAuth drop-in:** replace `TenantKeyTokenVerifier` with
  `JWTVerifier(jwks_uri=…, issuer=…, audience="mcp")` (FastMCP
  `fastmcp.server.auth.providers.jwt`). The query layer is token-agnostic; claims
  just need `tenant_id/role_name/schema_name`. Supports SSO clients (Keycloak,
  Auth0, Entra) — FastMCP has providers for these.
- **Horizontal scale:** `http_app(stateless_http=True)` (no session affinity).
- **Audit/RBAC depth:** `mcp.mcp_audit` is written on every guarded call; a future
  `MultiAuth` could combine a customer key with a per-agent key.

---

## 12. Defaults chosen (please confirm / change)

- **One FastMCP HTTP server** serves all tenants; per-request tenant scoping.
- **API-key bearer auth now** (JWT/OAuth is a documented swap, not built).
- **Isolation = per-tenant read-only role + per-tenant schema + RLS** (all three).
- **Tools:** curated set **and** `run_readonly_sql` (guarded via `sqlglot`),
  `query` default, `sql`/`export` opt-in.
- **Limits:** statement timeout **5s**, default `limit` **100**, max **1000**.
- **DB:** local PostgreSQL (`localhost:5432`), service role `mcp_service`, control
  schema `mcp`, demo data in tenant schemas `tenant_a`, `tenant_b`.
- **Secrets in env** (`.env`): service DB password, key material not stored,
  `statement_timeout`, host/port. `.env` untracked; `.env.example` tracked.

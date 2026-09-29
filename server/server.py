from __future__ import annotations

from fastmcp import FastMCP
from fastmcp.server.dependencies import get_access_token

from .auth import TenantKeyTokenVerifier
from .config import get_settings
from .db import describe_table, export_table, list_tables
from .db import query_table, run_guarded_query, table_stats
from .guards import SQLGuardError
from .pool import db_lifespan, get_pool
from .registry import get_tenant
from .ui import dashboard, explore_table, visualize


async def _require_tenant():
    token = get_access_token()
    if token is None:
        raise SQLGuardError("not authenticated")
    claims = token.claims or {}
    tenant_id = claims.get("tenant_id")
    if tenant_id is None:
        raise SQLGuardError("missing tenant_id claim")
    tenant = await get_tenant(get_pool(), tenant_id)
    if tenant is None or tenant.status != "active":
        raise SQLGuardError("tenant not found or inactive")
    return tenant, claims


def _scope_ok(claims, scope):
    return scope in (claims.get("scopes") or [])


def build_server():
    settings = get_settings()
    verifier = TenantKeyTokenVerifier(
        base_url=settings.base_url,
        required_scopes=settings.required_scopes,
    )
    instructions = (
        "Tenant-scoped, read-only PostgreSQL access. Every query is scoped to the "
        "authenticated tenant and is strictly read-only. Some tools render an "
        "interactive UI (charts/tables/dashboard) inside the conversation."
    )
    mcp = FastMCP(
        name="mcp-over-postgres",
        instructions=instructions,
        auth=verifier,
        lifespan=db_lifespan,
    )
    register_tools(mcp)
    return mcp


def register_tools(mcp):
    @mcp.tool(name="whoami")
    async def whoami():
        token = get_access_token()
        claims = (token.claims or {}) if token else {}
        return {
            "tenant_id": claims.get("tenant_id"),
            "tenant_name": claims.get("tenant_name"),
            "role_name": claims.get("role_name"),
            "schema_name": claims.get("schema_name"),
            "scopes": claims.get("scopes", []),
        }

    @mcp.tool(name="list_tables")
    async def list_tables_tool():
        tenant, _claims = await _require_tenant()
        return await list_tables(get_pool(), tenant)

    @mcp.tool(name="describe_table")
    async def describe_table_tool(table: str):
        tenant, _claims = await _require_tenant()
        try:
            return await describe_table(get_pool(), tenant, table)
        except SQLGuardError as exc:
            return {"error": str(exc)}

    @mcp.tool(name="query_rows")
    async def query_rows(
        table: str,
        limit: int = 100,
        where: str | None = None,
        order_by: str | None = None,
    ):
        tenant, claims = await _require_tenant()
        settings = get_settings()
        safe_limit = min(max(limit, 1), settings.max_row_limit)
        try:
            return await query_table(
                get_pool(),
                tenant,
                table,
                limit=safe_limit,
                where=where,
                order_by=order_by,
                client_id=claims.get("tenant_id"),
            )
        except SQLGuardError as exc:
            return {"error": str(exc)}

    @mcp.tool(name="get_stats")
    async def get_stats_tool(table: str):
        tenant, _claims = await _require_tenant()
        try:
            return await table_stats(get_pool(), tenant, table)
        except SQLGuardError as exc:
            return {"error": str(exc)}

    @mcp.tool(name="run_readonly_sql")
    async def run_readonly_sql(sql: str, limit: int = 100):
        tenant, claims = await _require_tenant()
        if not _scope_ok(claims, "sql"):
            return {"error": "the sql scope is required for run_readonly_sql"}
        settings = get_settings()
        safe_limit = min(max(limit, 1), settings.max_row_limit)
        try:
            return await run_guarded_query(
                get_pool(),
                tenant,
                sql,
                limit=safe_limit,
                client_id=claims.get("tenant_id"),
            )
        except SQLGuardError as exc:
            return {"error": str(exc)}

    @mcp.tool(name="export_dataset")
    async def export_dataset_tool(table: str, fmt: str = "csv", limit: int = 1000):
        tenant, claims = await _require_tenant()
        if not _scope_ok(claims, "export"):
            return {"error": "the export scope is required for export_dataset"}
        settings = get_settings()
        safe_limit = min(max(limit, 1), settings.max_row_limit)
        try:
            content = await export_table(
                get_pool(),
                tenant,
                table,
                fmt=fmt,
                limit=safe_limit,
                client_id=claims.get("tenant_id"),
            )
            mime = "text/csv" if fmt == "csv" else "application/json"
            return {"content": content, "mime": mime}
        except SQLGuardError as exc:
            return {"error": str(exc)}

    # Interactive UI tools (FastMCP "Apps" / Prefab). These return a Prefab UI the
    # host renders in-conversation. They reuse the same tenant-scoped, read-only,
    # guarded accessors, so isolation is unchanged; the UI is a presentation layer.

    @mcp.tool(name="explore_table", app=True)
    async def explore_table_tool(table: str, limit: int = 100):
        """Render a table as a searchable, sortable interactive UI."""
        tenant, _claims = await _require_tenant()
        settings = get_settings()
        safe_limit = min(max(limit, 1), settings.max_row_limit)
        try:
            return await explore_table(
                get_pool(), tenant, table, limit=safe_limit
            )
        except SQLGuardError as exc:
            return {"error": str(exc)}

    @mcp.tool(name="dashboard", app=True)
    async def dashboard_tool():
        """Render a dashboard (KPIs + chart + overview) of this tenant's data."""
        tenant, _claims = await _require_tenant()
        return await dashboard(get_pool(), tenant)

    @mcp.tool(name="visualize", app=True)
    async def visualize_tool(sql: str, limit: int = 100):
        """Render a guarded, read-only SELECT as an interactive chart/table."""
        tenant, claims = await _require_tenant()
        if not _scope_ok(claims, "sql"):
            return {"error": "the sql scope is required for visualize"}
        settings = get_settings()
        safe_limit = min(max(limit, 1), settings.max_row_limit)
        try:
            return await visualize(
                get_pool(), tenant, sql, limit=safe_limit
            )
        except SQLGuardError as exc:
            return {"error": str(exc)}


app = build_server()

# `fastmcp run server.server:app` uses this FastMCP instance directly.
#
# For uvicorn we expose the Starlette HTTP app (it carries the db_lifespan that
# opens the pool): `uvicorn server.server:asgi_app --host 0.0.0.0 --port 8000`.
asgi_app = app.http_app(path=get_settings().mcp_path)

if __name__ == "__main__":
    settings = get_settings()
    app.run(
        transport="http",
        host=settings.http_host,
        port=settings.http_port,
        path=settings.mcp_path,
    )

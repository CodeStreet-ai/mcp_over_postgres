"""Database access: an asyncpg pool plus a per-tenant query executor."""

from __future__ import annotations

import re
import time
from contextlib import asynccontextmanager

import asyncpg
import sqlglot
from sqlglot import exp

from .config import get_settings
from .guards import SQLGuardError, guard_sql
from .registry import Tenant, write_audit


_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]+$")


def _quote_ident(name: str) -> str:
    if not _IDENT_RE.match(name or ""):
        raise SQLGuardError(f"unsafe identifier: {name!r}")
    return '"' + name.replace('"', '""') + '"'


async def create_pool(service_dsn, min_size=1, max_size=8):
    return await asyncpg.create_pool(dsn=service_dsn, min_size=min_size, max_size=max_size)


async def close_pool(pool):
    await pool.close()


def clamp_limit(limit, settings):
    if limit is None or limit <= 0:
        return settings.default_row_limit
    return min(limit, settings.max_row_limit)


@asynccontextmanager
async def _connect_as_tenant(pool, tenant, statement_timeout_ms):
    timeout = int(statement_timeout_ms)
    async with pool.acquire() as conn:
        async with conn.transaction():
            role = _quote_ident(tenant.role_name)
            schema = _quote_ident(tenant.schema_name)
            await conn.execute("SET LOCAL ROLE " + role)
            await conn.execute("SET LOCAL search_path = " + schema + ", pg_catalog")
            await conn.execute(f"SET LOCAL statement_timeout = {timeout}")
            yield conn


async def run_guarded_query(pool, tenant, raw_sql, limit=None, client_id=None):
    settings = get_settings()
    guarded = guard_sql(raw_sql, tenant.schema_name)
    sql = _prepend_limit(guarded.normalized, clamp_limit(limit, settings))
    started = time.perf_counter()
    async with _connect_as_tenant(pool, tenant, settings.statement_timeout_ms) as conn:
        try:
            rows = await conn.fetch(sql)
        except Exception as exc:
            await write_audit(pool, tenant_id=tenant.tenant_id, client_id=client_id,
                tool="run_readonly_sql", ok=False,
                error=f"{type(exc).__name__}: {exc}",
                detail={"sql": guarded.original})
            raise SQLGuardError(f"query execution failed: {exc}") from exc
    elapsed_ms = int((time.perf_counter() - started) * 1000)
    await write_audit(pool, tenant_id=tenant.tenant_id, client_id=client_id,
        tool="run_readonly_sql", ok=True,
        detail={"sql": guarded.original, "rows_returned": len(rows), "ms": elapsed_ms})
    return {"sql": guarded.original, "row_count": len(rows), "rows": _rows_to_dicts(rows)}


async def list_tables(pool, tenant):
    settings = get_settings()
    async with _connect_as_tenant(pool, tenant, settings.statement_timeout_ms) as conn:
        rows = await conn.fetch(
            "SELECT tablename FROM pg_catalog.pg_tables"
            " WHERE schemaname = $1 ORDER BY tablename",
            tenant.schema_name,
        )
    return [r["tablename"] for r in rows]


async def describe_table(pool, tenant, table):
    settings = get_settings()
    _assert_identifier(table)
    async with _connect_as_tenant(pool, tenant, settings.statement_timeout_ms) as conn:
        rows = await conn.fetch(
            "SELECT ordinal_position, column_name, data_type, is_nullable, column_default"
            " FROM information_schema.columns"
            " WHERE table_schema = $1 AND table_name = $2"
            " ORDER BY ordinal_position",
            tenant.schema_name,
            table,
        )
    return [{"position": r["ordinal_position"], "name": r["column_name"],
        "type": r["data_type"], "nullable": r["is_nullable"] == "YES",
        "default": r["column_default"]} for r in rows]


async def query_table(pool, tenant, table, limit=None, where=None, order_by=None, client_id=None):
    settings = get_settings()
    _assert_identifier(table)
    safe_limit = clamp_limit(limit, settings)
    table_ref = _quote_ident(table)

         # table is validated above; where/order_by are raw text that the final
    # guard_sql validates as a whole (table refs, statement type, denied funcs).
    parts = ["SELECT * FROM " + table_ref]
    if where:
         parts.append("WHERE " + where.strip())
    if order_by:
         parts.append("ORDER BY " + order_by.strip())
    select_sql = " ".join(parts)
    select_sql = _prepend_limit(select_sql, safe_limit)
    guarded = guard_sql(select_sql, tenant.schema_name)
    async with _connect_as_tenant(pool, tenant, settings.statement_timeout_ms) as conn:
        rows = await conn.fetch(guarded.normalized)
    await write_audit(pool, tenant_id=tenant.tenant_id, client_id=client_id,
        tool="query_rows", ok=True,
        detail={"table": table, "rows_returned": len(rows)})
    return {"table": table, "row_count": len(rows), "rows": _rows_to_dicts(rows)}


async def table_stats(pool, tenant, table):
    settings = get_settings()
    _assert_identifier(table)
    table_ref = _quote_ident(table)
    async with _connect_as_tenant(pool, tenant, settings.statement_timeout_ms) as conn:
        count_row = await conn.fetchrow(f"SELECT count(*) AS n FROM {table_ref}")
        out = {"table": table, "row_count": int(count_row["n"])}
        col = await conn.fetchrow(
             "SELECT column_name FROM information_schema.columns"
             " WHERE table_schema = $1 AND table_name = $2"
             " AND data_type IN ('integer','bigint','numeric')"
             " AND lower(column_name) NOT IN ('id','order_id', 'customer_id')"
             " AND coalesce(is_identity, 'NO') = 'NO'"
             " ORDER BY ordinal_position LIMIT 1",
            tenant.schema_name,
            table,
         )
        if col:
            col_name = col["column_name"]
            agg = await conn.fetchrow(
                f"SELECT min({col_name})::numeric AS min_v, "
                f"max({col_name})::numeric AS max_v, "
                f"avg({col_name})::numeric AS avg_v FROM {table_ref}")
            out["numeric_column"] = col_name
            out["min"] = None if agg["min_v"] is None else float(agg["min_v"])
            out["max"] = None if agg["max_v"] is None else float(agg["max_v"])
            out["avg"] = None if agg["avg_v"] is None else round(float(agg["avg_v"]), 4)
    return out


async def export_table(pool, tenant, table, fmt="csv", limit=None, client_id=None):
    settings = get_settings()
    _assert_identifier(table)
    limit_val = clamp_limit(limit, settings)
    data = await query_table(pool, tenant, table, limit=limit_val, client_id=client_id)
    if fmt == "json":
        import json
        return json.dumps(data["rows"], default=str, indent=2)
    if fmt == "csv":
        import csv
        import io
        buffer = io.StringIO()
        rows = data["rows"]
        if rows:
            writer = csv.DictWriter(buffer, fieldnames=list(rows[0].keys()))
            writer.writeheader()
            writer.writerows(rows)
        return buffer.getvalue()
    raise SQLGuardError(f"unknown export format {fmt!r}")


async def dashboard_data(pool, tenant, limit=None, client_id=None):
    """Gather the shapes needed to render the default tenant dashboard.

    Runs only against this tenant's schema/connection. Returns:
      - tables: the names of the tenant's base tables
      - per_table: for each table a small row sample + the first numeric/enum
        field for a KPI, plus an aggregate (count / a min/max/avg when a numeric
        column exists) suitable for quick KPI cards
      - orders: the tenant's orders (a representative table for the demo)

    Everything here is read-only and tenant-scoped exactly like the other
    accessors; the UI layer never opens its own connection.
    """
    tables = await list_tables(pool, tenant)
    per_table = []
    for name in tables:
        rows = await table_stats(pool, tenant, name)
        sample = await query_table(pool, tenant, name, limit=10, client_id=client_id)
        per_table.append({"name": name, "stats": rows, "sample": sample["rows"]})
    return {"tables": tables, "per_table": per_table, "limit": limit}



def _assert_identifier(name):
    if not name or not re.match(r"^[A-Za-z_][A-Za-z0-9_]+$", name):
        raise SQLGuardError(f"invalid identifier: {name!r}")
    try:
        guard_sql(f"SELECT 1 FROM {name}", "_dummy_schema")
    except SQLGuardError:
        raise
    except Exception as exc:
        raise SQLGuardError(f"invalid table name: {name!r}") from exc


def _prepend_limit(sql, limit):
    statement = sqlglot.parse_one(sql, read="postgres")
    if isinstance(statement, exp.Select):
        return statement.limit(limit).sql(dialect="postgres")
    return sql


def _rows_to_dicts(rows):
    out = []
    for row in rows:
        out.append({str(key): value for key, value in row.items()})
    return out


@asynccontextmanager
async def pool_lifespan(app=None, service_dsn=None, min_size=1, max_size=8):
    pool = None
    try:
        pool = await create_pool(service_dsn, min_size, max_size)
        yield pool
    finally:
        if pool is not None:
            await close_pool(pool)

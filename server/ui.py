"""Interactive UI tools (FastMCP "Apps" via Prefab).

These build Prefab UIs and hand them to the host as ``ToolResult`` values, so the
customer's AI client renders a live, interactive view (sortable/searchable
tables, charts, a dashboard) *inside the conversation* instead of a wall of JSON.

Security note: this module never opens a database connection and never builds SQL.
It only turns rows that already came back from the tenant-scoped, read-only,
guarded accessors in ``db.py`` into Prefab components. Every row here is the
caller's own data — the isolation guarantee is unchanged. The UI is a presentation
layer on top of those accessors.
    """

from __future__ import annotations

import numbers
from collections import Counter

from fastmcp.tools import ToolResult
from prefab_ui.app import PrefabApp
from prefab_ui.components import (
    Column,
    DataTable,
    DataTableColumn,
    H3,
    Metric,
    Row,
    Separator,
    Text,
)
from prefab_ui.components.charts import BarChart, ChartSeries

from .config import get_settings
from .registry import Tenant

# Cap how many columns/rows we push into a UI so a wide table or a huge result
# can't flood the host.
_MAX_COLUMNS = 12


def _is_number(value) -> bool:
    if value is None or isinstance(value, bool):
        return False
    if isinstance(value, numbers.Number):
        return True
    if isinstance(value, str):
        try:
            float(value)
            return True
        except ValueError:
            return False
    return False


def _num(value):
    if value is None:
        return 0.0
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _columns_for(rows: list[dict]) -> list[DataTableColumn]:
    if not rows:
        return []
    return [
        DataTableColumn(
            key=col,
            header=col.replace("_", " ").title(),
            sortable=True,
        )
        for col in list(rows[0].keys())[:_MAX_COLUMNS]
    ]


def _numeric_column(rows: list[dict]) -> str | None:
    if not rows:
        return None
    for key, value in rows[0].items():
        if key == "id":
            continue
        if _is_number(value):
            return key
    return None


def _categorical_column(rows: list[dict]) -> str | None:
    """Pick a low-cardinality non-numeric column to slice a chart by, if any."""
    if not rows:
        return None
    for key, value in rows[0].items():
        if key == "id" or _is_number(value):
            continue
        distinct = {str(r.get(key)) for r in rows if r.get(key) is not None}
        if 2 <= len(distinct) <= 8:
            return key
    return None


def _grouped_bars(rows: list[dict], x_key: str, y_key: str | None) -> list[dict]:
    if y_key is None:
        counts = Counter(str(r.get(x_key, "—")) for r in rows)
        return [{"category": k, "value": v} for k, v in counts.items()]
    totals: dict[str, float] = {}
    for row in rows:
        totals[str(row.get(x_key, "—"))] = totals.get(str(row.get(x_key, "—")), 0.0) + _num(row.get(y_key))
    return [{"category": k, "value": v} for k, v in totals.items()]


async def explore_table(pool, tenant: Tenant, table: str, limit=None) -> ToolResult:
    from .db import query_table

    settings = get_settings()
    safe_limit = limit or settings.default_row_limit
    data = await query_table(pool, tenant, table, limit=safe_limit)
    rows = data["rows"]

    with PrefabApp(title=f"{tenant.name} — {table}") as app:
        with Column(gap=4, css_class="p-6"):
            H3(f"{table} ({data['row_count']} rows)")
            if rows:
                with Row(gap=6):
                    Metric(label="Rows shown", value=data["row_count"])
                    Metric(label="Columns", value=len(rows[0]))
                Text(
                    "Use the search box and column headers to filter and sort.",
                    css_class="text-sm text-muted-foreground",
                )
                DataTable(
                    columns=_columns_for(rows),
                    rows=rows,
                    search=True,
                    paginated=True,
                )
            else:
                Text(f"No rows in {table!r}.", css_class="text-muted-foreground")

    summary = (
        f"Interactive table for '{table}': {data['row_count']} row(s), "
        f"{len(_columns_for(rows))} column(s), client-side sortable/searchable."
    )
    return ToolResult(content=summary, structured_content=app)


async def dashboard(pool, tenant: Tenant) -> ToolResult:
    from .db import dashboard_data

    bundle = await dashboard_data(pool, tenant)
    per_table = bundle["per_table"]

    chart_data: list[dict] = []
    chart_label = "row count per table"
    for entry in per_table:
        sample = entry["sample"]
        if not sample:
            continue
        x_key = _categorical_column(sample)
        y_key = _numeric_column(sample)
        if x_key:
            chart_data = _grouped_bars(sample, x_key, y_key)
            chart_label = f"{x_key} — {entry['name']}"
            break

    with PrefabApp(title=f"{tenant.name} — dashboard") as app:
        with Column(gap=4, css_class="p-6"):
            with Row(gap=4):
                Metric(label="Tables", value=len(bundle["tables"]))
                Metric(label="Data sets", value=len(per_table))
            H3("Per-table overview")
            DataTable(
                columns=[
                    DataTableColumn(key="name", header="Table", sortable=True),
                    DataTableColumn(key="rows", header="Rows", sortable=True),
                    DataTableColumn(key="numeric", header="Numeric column"),
                 ],
                rows=[
                    {
                        "name": entry["name"],
                        "rows": str(entry["stats"].get("row_count", 0)),
                        "numeric": entry["stats"].get("numeric_column") or "—",
                    }
                    for entry in per_table
                ],
                search=True,
            )
            if chart_data:
                Separator()
                H3(f"Chart: {chart_label}")
                BarChart(
                    data=chart_data,
                    series=[ChartSeries(dataKey="value", label=chart_label)],
                    xAxis="category",
                )

    kpi = "; ".join(
        f"{e['name']}={e['stats'].get('row_count', 0)} rows" for e in per_table
    )
    summary = (
        f"Dashboard for {tenant.name}: {len(bundle['tables'])} tables; {kpi}. "
        f"Renders KPI cards and a chart client-side."
    )
    return ToolResult(content=summary, structured_content=app)


async def visualize(pool, tenant: Tenant, sql: str, limit=None) -> ToolResult:
    from .db import run_guarded_query

    result = await run_guarded_query(pool, tenant, sql, limit=limit)
    rows = result["rows"]
    x_key = _categorical_column(rows)
    y_key = _numeric_column(rows)
    as_chart = bool(x_key and rows)

    with PrefabApp(title=f"{tenant.name} — query") as app:
        with Column(gap=4, css_class="p-6"):
            H3(f"{result['row_count']} row(s)")
            Text(result["sql"], css_class="text-xs text-muted-foreground")
            if as_chart:
                data = _grouped_bars(rows, x_key, y_key)
                with Row(gap=6):
                    Metric(label="Rows", value=result["row_count"])
                BarChart(
                    data=data,
                    series=[ChartSeries(dataKey="value", label=y_key or "count")],
                    xAxis="category",
                )
            else:
                DataTable(
                    columns=_columns_for(rows),
                    rows=rows,
                    search=True,
                    paginated=True,
                )

    view = "chart" if as_chart else "table"
    summary = (
        f"Rendered '{sql}' for {tenant.name}: {result['row_count']} row(s) "
        f"as an interactive {view}."
    )
    return ToolResult(content=summary, structured_content=app)

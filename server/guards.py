"""Fail-closed SQL guard for the ``run_readonly_sql`` tool.

Two independent layers protect tenant data:

1. The database layer (per-tenant read-only role + schema + RLS) makes writes and
   cross-tenant reads *impossible* regardless of what SQL is run.
2. This module makes *accidental* bad SQL *rejected* early.

The guard is intentionally conservative: anything it cannot positively confirm as a
single read-only, tenant-local statement is denied.
"""

from __future__ import annotations

from dataclasses import dataclass

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError

DENIED_FUNCTIONS: frozenset[str] = frozenset({
    "dblink", "dblink_exec", "dblink_sql",
    "lo_import", "lo_export", "lo_get", "lo_put", "lo_read", "lo_write",
    "pg_read_file", "pg_read_binary_file", "pg_sleep",
    "pg_terminate_backend", "pg_cancel_backend", "pg_reload_conf",
    "create_function", "dblink_connection", "pg_export_server",
})

ALLOWED_COMMANDS: frozenset[str] = frozenset({"EXPLAIN", "SHOW"})


class SQLGuardError(ValueError):
    """Raised when a statement fails the read-only / tenant-local guard."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(slots=True)
class GuardedSQL:
    original: str
    normalized: str
    statement_type: str


def guard_sql(sql: str, tenant_schema: str) -> GuardedSQL:
    """Validate ``sql`` is a single read-only, tenant-local statement.

    Raises :class:`SQLGuardError` otherwise.
    """
    if not sql or not sql.strip():
        raise SQLGuardError("empty statement")

    _reject_comments_and_multi(sql)

    try:
        statements = sqlglot.parse(sql, read="postgres")
    except ParseError as exc:
        raise SQLGuardError(f"could not parse statement: {exc}") from exc

    statements = [s for s in statements if s is not None]
    if len(statements) == 0:
        raise SQLGuardError("empty statement")
    if len(statements) > 1:
        raise SQLGuardError("only a single SQL statement is allowed")

    statement = statements[0]
    statement_type = _validate_statement_type(statement)
    _validate_tables(statement, tenant_schema)
    _validate_functions(statement)

    return GuardedSQL(
        original=sql.strip(),
        normalized=statement.sql(dialect="postgres"),
        statement_type=statement_type,
    )


def _reject_comments_and_multi(sql: str) -> None:
    stripped = sql.strip().rstrip(";").strip()
    if not stripped:
        raise SQLGuardError("empty statement")
    if "--" in stripped or "/*" in stripped or "*/" in stripped:
        raise SQLGuardError("SQL comments are not allowed")
    if ";" in _strip_literals(stripped):
        raise SQLGuardError("multiple SQL statements are not allowed")


def _strip_literals(sql: str) -> str:
    out: list[str] = []
    in_single = in_double = in_dollar = False
    i = 0
    while i < len(sql):
        ch = sql[i]
        if in_dollar:
            if sql.startswith("$$", i):
                in_dollar = False
                out.append("$_")
                i += 2
                continue
            i += 1
            continue
        if ch == "'":
            in_single = not in_single
            i += 1
            continue
        if ch == '"':
            in_double = not in_double
            i += 1
            continue
        if sql.startswith("$$", i) and not (in_single or in_double):
            in_dollar = True
            out.append("$_")
            i += 2
            continue
        if in_single or in_double or in_dollar:
            i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _validate_statement_type(statement: exp.Expression) -> str:
    if isinstance(statement, exp.Query):
        return "query"
    if isinstance(statement, exp.Command):
        first_word = str(statement.name).upper() if getattr(statement, "name", None) else ""
        if first_word not in ALLOWED_COMMANDS:
            raise SQLGuardError(f"only EXPLAIN/SHOW commands are allowed, got {first_word!r}")
        return f"command:{first_word}"
    raise SQLGuardError(
        "only read-only SELECT/EXPLAIN/SHOW is allowed, got a "
        f"{type(statement).__name__} statement"
    )


def _validate_tables(statement: exp.Expression, tenant_schema: str) -> None:
    for table in statement.find_all(exp.Table):
        catalog = table.args.get("catalog")
        if catalog is not None:
            raise SQLGuardError(
                "cross-database references are not allowed "
                f"(catalog {table.args['catalog'].sql()!r})"
            )
        db = table.args.get("db")
        if db is not None and db.name != tenant_schema:
            raise SQLGuardError(
                f"cross-tenant reference to schema {db.name!r} is not allowed; "
                f"only {tenant_schema!r} is accessible"
            )


def _validate_functions(statement: exp.Expression) -> None:
    for func in statement.find_all(exp.Func):
        name = getattr(func, "name", None)
        if name and str(name).lower() in DENIED_FUNCTIONS:
            raise SQLGuardError(f"function {name!r} is not allowed")

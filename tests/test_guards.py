"""Unit tests for the sqlglot SQL guard. No database required.

Covers the allow-list (SELECT / WITH→SELECT / EXPLAIN / SHOW) and the
deny-list (writes, DDL, DCL, stacked queries, SET, dangerous functions,
cross-tenant schema references). Every reject must raise SQLGuardError.
"""

from __future__ import annotations

import pytest

from server.guards import SQLGuardError, guard_sql

TENANT = "tenant_a"


def test_allows_plain_select():
    out = guard_sql("SELECT id, name FROM customers", TENANT)
    assert out.statement_type == "query"
    assert "SELECT" in out.normalized.upper()


def test_allows_cte_select():
    out = guard_sql("WITH ranked AS (SELECT customer_id, count(*) n FROM orders GROUP BY customer_id) SELECT * FROM ranked", TENANT)
    assert out.statement_type == "query"


def test_allows_explain_and_show():
    for sql in ("EXPLAIN SELECT 1", "SHOW search_path"):
        out = guard_sql(sql, TENANT)
        assert out.statement_type.startswith("command:")


def test_allows_tenant_qualified_reference():
    guard_sql("SELECT * FROM tenant_a.orders", TENANT)


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO orders (order_no) VALUES ('x')",
        "UPDATE customers SET mrr = 1",
        "DELETE FROM customers",
        "DROP TABLE orders",
        "CREATE TABLE x (id int)",
        "ALTER TABLE orders ADD COLUMN z int",
        "TRUNCATE orders",
        "GRANT SELECT ON orders TO mcp_readers",
        "DO $$ BEGIN PERFORM 42; END $$;",
        "COPY (SELECT 1) TO '/tmp/pwned.csv'",
    ],
)
def test_rejects_write_ddl_dcl_and_procedures(sql):
    with pytest.raises(SQLGuardError):
        guard_sql(sql, TENANT)


def test_rejects_stacked_queries():
    with pytest.raises(SQLGuardError):
        guard_sql("SELECT 1; DROP TABLE orders", TENANT)


def test_rejects_set_role_and_set_search_path():
    with pytest.raises(SQLGuardError):
        guard_sql("SET ROLE tenant_b_reader", TENANT)
    with pytest.raises(SQLGuardError):
        guard_sql("SET search_path = tenant_b", TENANT)


def test_rejects_cross_tenant_schema_reference():
    with pytest.raises(SQLGuardError):
        guard_sql("SELECT * FROM tenant_b.orders", TENANT)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM dblink('host=db','SELECT 1') AS t",
        "SELECT pg_read_file('/etc/passwd')",
        "SELECT pg_sleep(5)",
        "SELECT lo_import('/etc/passwd')",
        "SELECT pg_terminate_backend(1)",
    ],
)
def test_rejects_dangerous_functions(sql):
    with pytest.raises(SQLGuardError):
        guard_sql(sql, TENANT)


def test_rejects_empty():
    with pytest.raises(SQLGuardError):
        guard_sql("   ", TENANT)


def test_rejects_comment_sneak_attack():
    with pytest.raises(SQLGuardError):
        guard_sql("SELECT 1;-- DROP TABLE orders", TENANT)

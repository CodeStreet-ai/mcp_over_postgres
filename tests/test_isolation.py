"""Tenant isolation at the database layer.

These tests prove the hard guarantee: each tenant's read-only Postgres role can
reach *only* its own schema. They connect as the privileged service role and then
``SET LOCAL ROLE`` into a tenant's reader role — exactly what the server does per
request — and assert the role itself blocks cross-tenant reads and all writes,
regardless of the SQL guard.
"""

from __future__ import annotations

from contextlib import asynccontextmanager

import asyncpg
import pytest

TENANT_A = "11111111-1111-1111-1111-111111111111"
TENANT_B = "22222222-2222-2222-2222-222222222222"


@asynccontextmanager
async def _session(conn, role: str, schema: str, timeout_ms: int = 5000):
    """Yield a connection that has become the tenant's read-only role."""
    async with conn.transaction():
        await conn.execute(f'SET LOCAL ROLE "{role}"')
        await conn.execute(f'SET LOCAL search_path = {schema}, pg_catalog')
        await conn.execute(f"SET LOCAL statement_timeout = {timeout_ms}")
        yield conn


async def _connect(service_dsn):
    return await asyncpg.connect(dsn=service_dsn)


async def test_tenant_a_cannot_read_tenant_b(service_dsn):
    conn = await _connect(service_dsn)
    try:
        async with _session(conn, "tenant_a_reader", "tenant_a"):
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await conn.fetch("SELECT * FROM tenant_b.orders")
    finally:
        await conn.close()


async def test_tenant_b_cannot_read_tenant_a(service_dsn):
    conn = await _connect(service_dsn)
    try:
        async with _session(conn, "tenant_b_reader", "tenant_b"):
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await conn.fetch("SELECT * FROM tenant_a.orders")
    finally:
        await conn.close()


async def test_reader_role_blocks_writes(service_dsn):
    conn = await _connect(service_dsn)
    try:
        async with _session(conn, "tenant_a_reader", "tenant_a"):
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await conn.execute("INSERT INTO orders (order_no) VALUES ('HACK')")
        async with _session(conn, "tenant_a_reader", "tenant_a"):
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await conn.execute("UPDATE customers SET mrr = 0")
        async with _session(conn, "tenant_a_reader", "tenant_a"):
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await conn.execute("CREATE TABLE pwned (id int)")
    finally:
        await conn.close()


async def test_reader_role_cannot_reach_other_schemas_objects(service_dsn):
    conn = await _connect(service_dsn)
    try:
        async with _session(conn, "tenant_a_reader", "tenant_a"):
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await conn.fetch("SELECT * FROM tenant_b.customers")
    finally:
        await conn.close()


async def test_each_tenant_sees_distinct_rows(service_dsn):
    a = await _connect(service_dsn)
    b = await _connect(service_dsn)
    try:
        async with _session(a, "tenant_a_reader", "tenant_a") as ca:
            a_rows = await ca.fetch("SELECT order_no FROM orders ORDER BY order_no")
        async with _session(b, "tenant_b_reader", "tenant_b") as cb:
            b_rows = await cb.fetch("SELECT order_no FROM orders ORDER BY order_no")
    finally:
        await a.close()
        await b.close()

    a_order_nos = [r["order_no"] for r in a_rows]
    b_order_nos = [r["order_no"] for r in b_rows]

    assert a_order_nos != b_order_nos
    assert all(n.startswith("A-") for n in a_order_nos)
    assert all(n.startswith("B-") for n in b_order_nos)

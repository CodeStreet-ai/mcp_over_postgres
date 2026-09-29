"""Authentication: which keys are accepted or rejected by the verifier.

Drives the real, DB-backed `TenantKeyTokenVerifier` against the seeded keys plus
synthetic rows (expired / disabled / wrong scope). A good `query`-scoped key
yields an `AccessToken` carrying the tenant claims; any bad key yields `None`.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import asyncpg
import pytest

from server.auth import TenantKeyTokenVerifier
from server.registry import generate_api_key, key_display, key_hash, resolve_by_key

TENANT_A = "11111111-1111-1111-1111-111111111111"


@pytest.fixture
def verifier(db_pool):
    return TenantKeyTokenVerifier(required_scopes=["query"])


async def _insert_key(admin_dsn, scopes, *, disabled=False, expires_at=None, label="synthetic"):
    """Insert a key row for the demo tenant and return its raw value."""
    conn = await asyncpg.connect(dsn=admin_dsn)
    raw = generate_api_key()
    try:
        await conn.execute(
              "INSERT INTO mcp.mcp_api_keys "
              "(tenant_id, key_hash, prefix, scopes, label, disabled, expires_at) "
              "VALUES ($1, $2, $3, $4, $5, $6, $7)",
            TENANT_A,
            key_hash(raw),
            key_display(raw),
            scopes,
            label,
            disabled,
            expires_at,
         )
    finally:
        await conn.close()
    return raw


async def test_unknown_key_rejected(service_dsn, verifier):
    assert await verifier.verify_token("amcp_does_not_exist") is None


async def test_good_query_key_accepted(service_dsn, key_a, verifier):
    token = await verifier.verify_token(key_a)
    assert token is not None
    assert token.client_id == TENANT_A
    assert token.subject == TENANT_A
    assert token.claims["role_name"] == "tenant_a_reader"
    assert token.claims["schema_name"] == "tenant_a"
    assert "query" in token.scopes


async def test_expired_key_rejected(admin_dsn, service_dsn, verifier):
    expired = datetime.now(timezone.utc) - timedelta(minutes=5)
    raw = await _insert_key(admin_dsn, ["query"], expires_at=expired)
    assert await verifier.verify_token(raw) is None


async def test_disabled_key_rejected(admin_dsn, service_dsn, verifier):
    raw = await _insert_key(admin_dsn, ["query"], disabled=True)
    assert await verifier.verify_token(raw) is None


async def test_missing_required_scope_rejected(admin_dsn, service_dsn, verifier):
      # A key lacking the required `query` scope fails verification.
    raw = await _insert_key(admin_dsn, ["sql"])
    assert await verifier.verify_token(raw) is None


async def test_optional_scope_key_accepted(admin_dsn, service_dsn, verifier):
      # With `query` present (plus the optional scopes) the key is accepted.
    raw = await _insert_key(admin_dsn, ["query", "sql", "export"])
    token = await verifier.verify_token(raw)
    assert token is not None
    assert set(token.scopes) == {"query", "sql", "export"}


async def test_key_stored_as_hash_only(admin_dsn, key_a):
      # Only the SHA-256 hash lives in the table; the raw key is never stored.
    conn = await asyncpg.connect(dsn=admin_dsn)
    try:
        row = await conn.fetchrow(
              "SELECT key_hash FROM mcp.mcp_api_keys WHERE key_hash = $1",
            key_hash(key_a),
          )
        assert row is not None
        assert key_hash(key_a) != key_a
         # The raw key, looked up by hash, still resolves to a real record.
        assert await resolve_by_key(conn, key_a) is not None
    finally:
        await conn.close()

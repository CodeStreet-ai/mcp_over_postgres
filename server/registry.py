from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from datetime import datetime, timezone

from asyncpg import Pool


def key_hash(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def key_display(raw: str) -> str:
    return raw[:12] + "…"


def generate_api_key() -> str:
    return "amcp_" + secrets.token_urlsafe(32)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(slots=True)
class Tenant:
    tenant_id: str
    name: str
    role_name: str
    schema_name: str
    status: str
    default_scope: list[str]


@dataclass(slots=True)
class KeyRecord:
    id: str
    tenant_id: str
    key_hash: str
    prefix: str
    scopes: list[str]
    label: str | None
    expires_at: datetime | None
    disabled: bool

    def is_usable(self, now: datetime | None = None) -> bool:
        if self.disabled:
            return False
        current = now or utcnow()
        if self.expires_at is not None and self.expires_at < current:
            return False
        return True


async def resolve_by_key(pool: Pool, raw_key: str) -> KeyRecord | None:
    row = await pool.fetchrow(
        """
        SELECT id, tenant_id, key_hash, prefix, scopes, label, expires_at, disabled
        FROM mcp.mcp_api_keys
        WHERE key_hash = $1
        """,
        key_hash(raw_key),
     )
    if row is None:
        return None
    return KeyRecord(
        id=row["id"],
        tenant_id=row["tenant_id"],
        key_hash=row["key_hash"],
        prefix=row["prefix"],
        scopes=list(row["scopes"] or []),
        label=row["label"],
        expires_at=row["expires_at"],
        disabled=bool(row["disabled"]),
    )


async def touch_key(pool: Pool, key_id: str) -> None:
    await pool.execute(
        "UPDATE mcp.mcp_api_keys SET last_used_at = $1 WHERE id = $2",
        utcnow(),
        key_id,
     )


async def get_tenant(pool: Pool, tenant_id: str) -> Tenant | None:
    row = await pool.fetchrow(
        "SELECT tenant_id, name, role_name, schema_name, status, default_scope "
        "FROM mcp.mcp_tenants WHERE tenant_id = $1",
        tenant_id,
     )
    if row is None:
        return None
    return Tenant(
        tenant_id=row["tenant_id"],
        name=row["name"],
        role_name=row["role_name"],
        schema_name=row["schema_name"],
        status=row["status"],
        default_scope=list(row["default_scope"] or []),
    )


async def write_audit(
    pool: Pool,
    *,
    tenant_id: str | None,
    client_id: str | None,
    tool: str,
    detail: dict | None,
    ok: bool,
    error: str | None = None,
) -> None:
    try:
        await pool.execute(
            """
            INSERT INTO mcp.mcp_audit
                (at, tenant_id, client_id, tool, detail, ok, error)
            VALUES ($1, $2, $3, $4, $5, $6, $7)
            """,
            utcnow(),
            tenant_id,
            client_id,
            tool,
            _to_jsonb(detail),
            ok,
            error,
        )
    except Exception:
         # audit must never break a tool call
        pass


def _to_jsonb(detail: dict | None) -> str:
    import json

    return json.dumps(detail or {})

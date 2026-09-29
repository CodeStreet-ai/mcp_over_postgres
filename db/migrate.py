"""Idempotent migration: control plane + tenant isolation + seed + demo keys.

Connects as the admin role (peer/trust, no password), creates the database and the
service role, applies the SQL files in db/, and ensures one demo API key per tenant.
Re-running is safe.

Usage:  uv run python db/migrate.py
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import secrets
import sys
from pathlib import Path

import asyncpg

HERE = Path(__file__).resolve().parent
PROJECT_ROOT = HERE.parent
if str(PROJECT_ROOT) not in sys.path:
     sys.path.insert(0, str(PROJECT_ROOT))
SQL_DIR = HERE

from server.registry import key_display

DEMO_TENANTS = [
    # (tenant_id, label, scopes)
    ("11111111-1111-1111-1111-111111111111", "demo-a", "{query,sql,export}"),
    ("22222222-2222-2222-2222-222222222222", "demo-b", "{query,sql,export}"),
]


def admin_dsn() -> str:
    user = os.environ.get("PG_ADMIN_USER") or "postgres"
    host = os.environ.get("PG_HOST", "127.0.0.1")
    port = int(os.environ.get("PG_PORT", "5432"))
    return f"postgresql://{user}@{host}:{port}/postgres"


def db_dsn(database: str) -> str:
    user = os.environ.get("PG_ADMIN_USER") or "postgres"
    host = os.environ.get("PG_HOST", "127.0.0.1")
    port = int(os.environ.get("PG_PORT", "5432"))
    return f"postgresql://{user}@{host}:{port}/{database}"


def service_password() -> str:
    pw = os.environ.get("PG_SERVICE_PASSWORD", "").strip()
    if pw:
        return pw
    pw = "amsvc_" + secrets.token_urlsafe(24)
    os.environ["PG_SERVICE_PASSWORD"] = pw
    write_service_password_to_env(pw)
    return pw


def write_service_password_to_env(password: str) -> None:
    env_path = HERE.parent / ".env"
    lines: list[str] = []
    if env_path.exists():
        lines = env_path.read_text().splitlines()
    found = False
    for i, line in enumerate(lines):
        if line.startswith("PG_SERVICE_PASSWORD="):
            lines[i] = f"PG_SERVICE_PASSWORD={password}"
            found = True
            break
    if not found:
        lines.append(f"PG_SERVICE_PASSWORD={password}")
    env_path.write_text("\n".join(lines) + "\n")
    print(f"  wrote PG_SERVICE_PASSWORD to {env_path.name}")


def write_demo_keys_to_env(keys: dict[str, str]) -> None:
    env_path = HERE.parent / ".env"
    lines = env_path.read_text().splitlines() if env_path.exists() else []
    for label, raw in keys.items():
        name = "DEMO_API_KEY_" + label.split("-")[-1].upper()
        found = any(line.startswith(name + "=") for line in lines)
        if found:
            for i, line in enumerate(lines):
                if line.startswith(name + "="):
                    lines[i] = f"{name}={raw}"
                    break
        else:
            lines.append(f"{name}={raw}")
    env_path.write_text("\n".join(lines) + "\n")
    print(f"  wrote demo keys to {env_path.name} (DEMO_API_KEY_A / DEMO_API_KEY_B)")


async def ensure_database(admin: asyncpg.Connection, database: str) -> None:
    exists = await admin.fetchval("SELECT 1 FROM pg_database WHERE datname = $1", database)
    if not exists:
        await admin.execute(
            # database names are not parameterisable; this is a controlled constant.
            f'CREATE DATABASE "{database}"'
        )
        print(f"  created database {database!r}")
    else:
        print(f"  database {database!r} exists")
    await admin.execute(f'GRANT CONNECT ON DATABASE "{database}" TO PUBLIC')


async def apply_sql_file(conn: asyncpg.Connection, path: Path, service_password: str) -> None:
    sql = path.read_text()
    if "__SERVICE_PASSWORD__" in sql:
        sql = sql.replace("__SERVICE_PASSWORD__", service_password)
    await conn.execute(sql)
    print(f"  applied {path.name}")


async def ensure_demo_keys(database: str) -> dict[str, str]:
    conn = await asyncpg.connect(dsn=db_dsn(database))
    keys: dict[str, str] = {}
    try:
        for tenant_id, label, scopes in DEMO_TENANTS:
            existing = await conn.fetchrow(
                 "SELECT id, prefix FROM mcp.mcp_api_keys "
                "WHERE tenant_id = $1 AND label = $2 AND disabled = false",
                tenant_id, label,
             )
            if existing:
                print(f"  key for {label}: {existing['prefix']} (exists)")
                continue
            raw = "amcp_" + secrets.token_urlsafe(32)
            await conn.execute(
                 "INSERT INTO mcp.mcp_api_keys (tenant_id, key_hash, prefix, scopes, label) "
                "VALUES ($1, $2, $3, $4, $5)",
                tenant_id,
                hashlib.sha256(raw.encode()).hexdigest(),
                key_display(raw),
                 [s for s in scopes.strip("{}").split(",")],
                label,
             )
            print(f"  generated key for {label}: {raw}")
            keys[label] = raw
    finally:
        await conn.close()
    if keys:
        write_demo_keys_to_env(keys)
    return keys


async def main() -> None:
    database = os.environ.get("PG_DATABASE", "mcp_demo")
    print(f"Migrating database {database!r} …")

    admin = await asyncpg.connect(dsn=admin_dsn())
    try:
        await ensure_database(admin, database)
    finally:
        await admin.close()

    conn = await asyncpg.connect(dsn=db_dsn(database))
    try:
        password = service_password()
        for name in ("0001_control_plane.sql", "0002_isolation.sql", "0003_seed.sql"):
            await apply_sql_file(conn, SQL_DIR / name, password)
    finally:
        await conn.close()

    await ensure_demo_keys(database)
    print("Migration complete.")


if __name__ == "__main__":
    asyncio.run(main())

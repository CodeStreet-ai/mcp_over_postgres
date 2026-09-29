"""Shared pytest fixtures.

Tests that need a database use the local PostgreSQL instance pointed to by the
``.env`` file (run ``uv run python db/migrate.py`` first). The HTTP integration
tests start the real ASGI app in-process on a free port and drive it with a
FastMCP client using bearer auth — the actual customer-facing surface.
"""

from __future__ import annotations

import os
import socket
import sys
import threading
import time
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


def _load_env() -> dict[str, str]:
    env: dict[str, str] = {}
    path = Path(__file__).resolve().parent.parent / ".env"
    if not path.exists():
        return env
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, _, value = line.partition("=")
        env[name.strip()] = value.strip().strip('"')
    return env


ENV = _load_env()


def _admin_dsn() -> str:
    host = ENV.get("PG_HOST", "127.0.0.1")
    port = int(ENV.get("PG_PORT", "5432"))
    user = ENV.get("PG_ADMIN_USER", "postgres")
    database = ENV.get("PG_DATABASE", "mcp_demo")
    return f"postgresql://{user}@{host}:{port}/{database}"


def _service_dsn() -> str:
    host = ENV.get("PG_HOST", "127.0.0.1")
    port = int(ENV.get("PG_PORT", "5432"))
    user = ENV.get("PG_SERVICE_USER", "mcp_service")
    password = ENV.get("PG_SERVICE_PASSWORD", "")
    database = ENV.get("PG_DATABASE", "mcp_demo")
    if password:
        return f"postgresql://{user}:{password}@{host}:{port}/{database}"
    return f"postgresql://{user}@{host}:{port}/{database}"


def _db_available() -> bool:
    try:
        import asyncio

        import asyncpg

        async def _check() -> None:
            conn = await asyncpg.connect(dsn=_admin_dsn(), timeout=3)
            await conn.close()

        asyncio.run(_check())
    except Exception:
        return False
    return True


HAS_DB = _db_available()

pytestmark = pytest.mark.skipif(
    not HAS_DB,
    reason="local PostgreSQL not reachable; run db/migrate.py first",
)


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


@pytest.fixture(scope="session")
def admin_dsn() -> str:
    return _admin_dsn()


@pytest.fixture(scope="session")
def service_dsn() -> str:
    return _service_dsn()


@pytest.fixture(scope="session")
def key_a() -> str:
    return ENV["DEMO_API_KEY_A"]


@pytest.fixture(scope="session")
def key_b() -> str:
    return ENV["DEMO_API_KEY_B"]


@pytest.fixture(scope="session")
async def db_pool(service_dsn):
    """Open the shared asyncpg pool the verifier/registry use (pool.py global)."""
    import asyncpg

    import server.pool as pool_mod

    pool = await asyncpg.create_pool(dsn=service_dsn, min_size=1, max_size=8)
    try:
        pool_mod._pool = pool
        yield
    finally:
        if pool_mod._pool is not None:
            await pool_mod._pool.close()
        pool_mod._pool = None


@pytest.fixture(scope="session")
def server_base_url():
    """Start the real ASGI app on a free port and yield its /mcp base URL."""
    import uvicorn

    from server.server import asgi_app

    port = _free_port()
    server = uvicorn.Server(
        uvicorn.Config(asgi_app, host="127.0.0.1", port=port, log_level="error")
    )

    def _run() -> None:
        server.run()

    thread = threading.Thread(target=_run, daemon=True)
    thread.start()

    deadline = time.time() + 15
    while time.time() < deadline:
        if server.started:
            break
        time.sleep(0.1)
    if not server.started:
        pytest.fail("server did not start in time")

    base = f"http://127.0.0.1:{port}/mcp"
    yield base

    server.should_exit = True
    thread.join(timeout=5)

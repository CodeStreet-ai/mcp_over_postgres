# Shared asyncpg pool (own module to avoid import cycles).

from __future__ import annotations

from contextlib import asynccontextmanager

import asyncpg

from .config import get_settings

_pool: asyncpg.Pool | None = None


def get_pool():
    if _pool is None:
        raise RuntimeError("database pool not initialised (lifespan not running)")
    return _pool


@asynccontextmanager
async def db_lifespan(app):
    global _pool
    settings = get_settings()
    pool = await asyncpg.create_pool(
        dsn=settings.dsn,
        min_size=settings.pool_min,
        max_size=settings.pool_size,
    )
    _pool = pool
    try:
        yield
    finally:
        if _pool is not None:
            await _pool.close()
            _pool = None

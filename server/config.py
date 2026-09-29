from __future__ import annotations

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    pg_host: str = "127.0.0.1"
    pg_port: int = 5432
    pg_database: str = "mcp_demo"
    pg_admin_user: str = "adebayoakinlalu"

    pg_service_user: str = "mcp_service"
    pg_service_password: str = Field(default="", repr=False)

    pool_size: int = 8
    pool_min: int = 1

    statement_timeout_ms: int = 5000
    default_row_limit: int = 100
    max_row_limit: int = 1000

    http_host: str = "0.0.0.0"
    http_port: int = 8000
    mcp_path: str = "/mcp"
    base_url: str = "http://localhost:8000"

    required_scopes: list[str] = Field(default_factory=lambda: ["query"])
    allow_sql_scope: bool = True

    @property
    def dsn(self) -> str:
        user = self.pg_service_user
        host = self.pg_host
        port = self.pg_port
        database = self.pg_database
        if self.pg_service_password:
            return f"postgresql://{user}:{_urlpw(self.pg_service_password)}@{host}:{port}/{database}"
        return f"postgresql://{user}@{host}:{port}/{database}"


def _urlpw(value: str) -> str:
    import urllib.parse

    return urllib.parse.quote(value, safe="")


@lru_cache
def get_settings() -> Settings:
    return Settings()

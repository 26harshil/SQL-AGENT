from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from pydantic import BaseModel, Field


class Settings(BaseModel):
    app_name: str = "SQL-AGENT API"
    app_version: str = "1.0.0"
    api_prefix: str = "/api/v1"
    frontend_origins: list[str] = Field(
        default_factory=lambda: [
            origin.strip()
            for origin in os.getenv(
                "FRONTEND_ORIGINS",
                "http://localhost:3000,http://127.0.0.1:3000,http://localhost:3001,http://127.0.0.1:3001",
            ).split(",")
            if origin.strip()
        ]
    )
    auth_mode: str = Field(default_factory=lambda: os.getenv("AUTH_MODE", "demo").lower())
    jwt_secret: str = Field(
        default_factory=lambda: os.getenv("API_JWT_SECRET", "dev-local-jwt-secret-change-in-production")
    )
    jwt_algorithm: str = "HS256"
    jwt_ttl_minutes: int = 480
    cookie_name: str = "sql_agent_session"
    csrf_cookie_name: str = "sql_agent_csrf"
    governance_db_path: Path = Field(default_factory=lambda: Path(os.getenv("GOVERNANCE_DB_PATH", "data/governance.db")))
    etl_workspace_root: Path = Field(default_factory=lambda: Path(os.getenv("ETL_WORKSPACE_ROOT", "raw_data")).resolve())
    default_schema: str = Field(default_factory=lambda: os.getenv("DEFAULT_PG_SCHEMA", "public"))


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    settings.governance_db_path.parent.mkdir(parents=True, exist_ok=True)
    settings.etl_workspace_root.mkdir(parents=True, exist_ok=True)
    return settings

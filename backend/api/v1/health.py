from __future__ import annotations

import os
import subprocess
from datetime import datetime, timezone

from fastapi import APIRouter, Depends

from backend.config import Settings, get_settings
from backend.schemas.common import HealthComponentStatus, HealthResponse
from utils.database import DatabaseUtil

router = APIRouter(tags=["Health"])


@router.get("/health", response_model=HealthResponse)
def health_check(settings: Settings = Depends(get_settings)) -> HealthResponse:
    components: list[HealthComponentStatus] = []

    # 1. PostgreSQL Reader Check
    try:
        db = DatabaseUtil()
        conn = db.get_connection()
        with conn.cursor() as cur:
            cur.execute("SELECT 1;")
            cur.fetchone()
        conn.close()
        components.append(HealthComponentStatus(name="postgresql", status="healthy", detail="Connected (read-only role)"))
    except Exception as exc:
        components.append(HealthComponentStatus(name="postgresql", status="unavailable", detail=str(exc)))

    # 2. Governance SQLite Store Check
    try:
        exists = settings.governance_db_path.exists()
        components.append(
            HealthComponentStatus(
                name="governance_store",
                status="healthy",
                detail="SQLite WAL store ready" if exists else "Will initialize on first write",
            )
        )
    except Exception as exc:
        components.append(HealthComponentStatus(name="governance_store", status="degraded", detail=str(exc)))

    # 3. Docker Sandbox Check
    try:
        proc = subprocess.run(["docker", "info", "--format", "{{.ServerVersion}}"], capture_output=True, text=True, timeout=3)
        if proc.returncode == 0:
            components.append(
                HealthComponentStatus(
                    name="docker_sandbox",
                    status="healthy",
                    detail=f"Docker v{proc.stdout.strip()}",
                )
            )
        else:
            components.append(
                HealthComponentStatus(
                    name="docker_sandbox",
                    status="degraded",
                    detail="Docker daemon not responding",
                )
            )
    except Exception:
        components.append(
            HealthComponentStatus(
                name="docker_sandbox",
                status="unavailable",
                detail="Docker CLI not available",
            )
        )

    overall = "healthy" if all(c.status == "healthy" for c in components) else "degraded"
    return HealthResponse(
        status=overall,
        version=settings.app_version,
        auth_mode=settings.auth_mode,
        enforce_four_eyes=os.getenv("ENFORCE_FOUR_EYES", "false").lower() == "true",
        components=components,
        checked_at=datetime.now(timezone.utc),
    )

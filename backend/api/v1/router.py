from __future__ import annotations

from fastapi import APIRouter

from backend.api.v1 import auth, dashboard, etl, health, history_audit, operations, schema, sql

api_v1_router = APIRouter()
api_v1_router.include_router(health.router)
api_v1_router.include_router(auth.router)
api_v1_router.include_router(dashboard.router)
api_v1_router.include_router(schema.router)
api_v1_router.include_router(sql.router)
api_v1_router.include_router(operations.router)
api_v1_router.include_router(etl.router)
api_v1_router.include_router(history_audit.router)

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, Query

from backend.config import Settings, get_settings
from backend.dependencies.auth import ActorContext, require_roles
from backend.schemas.audit import AuditLogResponse, ExecutionHistoryItem, ExecutionHistoryResponse
from backend.services.history_service import ExecutionHistoryService
from utils.audit_logger import AuditLogger

router = APIRouter(tags=["History & Audit"])


@router.get("/history", response_model=ExecutionHistoryResponse)
def list_execution_history(
    operation_type: Optional[str] = Query(default=None),
    status: Optional[str] = Query(default=None),
    category: Optional[str] = Query(default=None),
    table: Optional[str] = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
    settings: Settings = Depends(get_settings),
    _actor: ActorContext = Depends(require_roles("db_reader", "db_writer", "db_approver", "db_admin")),
) -> ExecutionHistoryResponse:
    res = ExecutionHistoryService(settings.governance_db_path).list_history(
        operation_type=operation_type,
        status=status,
        category=category,
        table=table,
        page=page,
        page_size=page_size,
    )
    return ExecutionHistoryResponse(
        items=[ExecutionHistoryItem(**item) for item in res["items"]],
        total=res["total"],
        page=res["page"],
        page_size=res["page_size"],
    )


@router.get("/audit", response_model=AuditLogResponse)
def list_audit_logs(
    limit: int = Query(default=100, ge=1, le=500),
    status: Optional[str] = Query(default=None),
    operation_type: Optional[str] = Query(default=None),
    table: Optional[str] = Query(default=None),
    settings: Settings = Depends(get_settings),
    _actor: ActorContext = Depends(require_roles("db_reader", "db_writer", "db_approver", "db_admin")),
) -> AuditLogResponse:
    events = AuditLogger(db_path=settings.governance_db_path).list_recent_events(limit=limit)
    filtered = []
    for ev in events:
        if status and ev.status.upper() != status.upper():
            continue
        if operation_type and ev.operation_type.upper() != operation_type.upper():
            continue
        if table and ev.target_table.lower() != table.lower():
            continue
        filtered.append(ev.model_dump(mode="json"))
    return AuditLogResponse(items=filtered, total=len(filtered))

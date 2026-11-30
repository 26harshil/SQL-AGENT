from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from backend.config import Settings, get_settings
from backend.dependencies.auth import ActorContext, require_roles
from backend.schemas.db_ops import (
    ApprovalActionRequest,
    CancelActionRequest,
    OperationDraftRequest,
    OperationDraftResponse,
    OperationExecutionResponse,
    OperationPreviewResponse,
    OperationStageRequest,
)
from backend.services.operation_draft_service import OperationDraftService
from utils.approval_service import ApprovalService

router = APIRouter(prefix="/database/operations", tags=["Controlled Database Operations"])


@router.post("/draft", response_model=OperationDraftResponse)
def create_operation_draft(
    body: OperationDraftRequest,
    actor: ActorContext = Depends(require_roles("db_writer", "db_admin")),
) -> OperationDraftResponse:
    return OperationDraftService().create_draft(body, actor=actor)


@router.post("/stage", response_model=OperationPreviewResponse)
def stage_operation(
    body: OperationStageRequest,
    actor: ActorContext = Depends(require_roles("db_writer", "db_admin")),
) -> OperationPreviewResponse:
    return OperationDraftService().stage_operation(body, actor=actor)


@router.get("/pending")
def list_pending_operations(
    limit: int = Query(default=25, ge=1, le=100),
    settings: Settings = Depends(get_settings),
    _actor: ActorContext = Depends(require_roles("db_reader", "db_writer", "db_approver", "db_admin")),
) -> dict:
    records = ApprovalService(db_path=settings.governance_db_path).list_approvals(status="PENDING", limit=limit)
    return {
        "items": [
            {
                "approval_id": r.approval_id,
                "operation_id": r.operation_id,
                "operation_type": r.operation_type,
                "target_table": r.target_table,
                "risk_level": r.risk_level,
                "plan_hash": r.plan_hash,
                "requested_by": r.requested_by,
                "expires_at": r.expires_at.isoformat(),
                "created_at": r.created_at.isoformat(),
            }
            for r in records
        ]
    }


@router.get("/{operation_id}/status", response_model=OperationPreviewResponse)
def get_operation_status(
    operation_id: str,
    _actor: ActorContext = Depends(require_roles("db_reader", "db_writer", "db_approver", "db_admin")),
) -> OperationPreviewResponse:
    return OperationDraftService().get_operation_status(operation_id)


@router.post("/{operation_id}/approve", response_model=OperationExecutionResponse)
def approve_operation(
    operation_id: str,
    body: ApprovalActionRequest,
    actor: ActorContext = Depends(require_roles("db_approver", "db_admin")),
) -> OperationExecutionResponse:
    return OperationDraftService().approve_operation(
        operation_id,
        approval_id=body.approval_id,
        plan_hash=body.plan_hash,
        actor=actor,
    )


@router.post("/{operation_id}/cancel", response_model=OperationExecutionResponse)
def cancel_operation(
    operation_id: str,
    body: CancelActionRequest,
    actor: ActorContext = Depends(require_roles("db_writer", "db_approver", "db_admin")),
) -> OperationExecutionResponse:
    return OperationDraftService().cancel_operation(
        operation_id,
        approval_id=body.approval_id,
        reason=body.reason,
        actor=actor,
    )

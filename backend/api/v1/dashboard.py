from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from backend.config import Settings, get_settings
from backend.dependencies.auth import ActorContext, require_roles
from backend.schemas.audit import ActivityPoint, DashboardSummaryResponse, ExecutionHistoryItem
from backend.services.history_service import ExecutionHistoryService
from utils.approval_service import ApprovalService

router = APIRouter(prefix="/dashboard", tags=["Dashboard"])


@router.get("/summary", response_model=DashboardSummaryResponse)
def get_dashboard_summary(
    days: int = Query(default=7, ge=1, le=90),
    settings: Settings = Depends(get_settings),
    _actor: ActorContext = Depends(require_roles("db_reader", "db_writer", "db_approver", "db_admin")),
) -> DashboardSummaryResponse:
    hist = ExecutionHistoryService(settings.governance_db_path)
    metrics = hist.get_dashboard_metrics(days=days)
    recent = hist.list_history(page=1, page_size=8)["items"]

    approval_svc = ApprovalService(db_path=settings.governance_db_path)
    pending = approval_svc.list_approvals(status="PENDING", limit=10)

    return DashboardSummaryResponse(
        total_sql_executions=metrics["total_sql_executions"],
        successful_queries=metrics["successful_queries"],
        pending_approvals_count=len(pending),
        etl_jobs_completed=metrics["etl_jobs_completed"],
        activity_series=[ActivityPoint(**pt) for pt in metrics["activity_series"]],
        recent_executions=[ExecutionHistoryItem(**item) for item in recent],
        pending_approvals=[
            {
                "approval_id": rec.approval_id,
                "operation_id": rec.operation_id,
                "operation_type": rec.operation_type,
                "target_table": rec.target_table,
                "risk_level": rec.risk_level,
                "requested_by": rec.requested_by,
                "expires_at": rec.expires_at.isoformat(),
                "created_at": rec.created_at.isoformat(),
            }
            for rec in pending
        ],
    )

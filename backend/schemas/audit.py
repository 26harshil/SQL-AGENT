from __future__ import annotations

from typing import Any, Optional
from pydantic import BaseModel, Field


class ExecutionHistoryItem(BaseModel):
    execution_id: str
    category: str
    operation_type: str
    actor_id: str
    user_request: str
    target_name: str = ""
    status: str
    duration_ms: float = 0.0
    affected_rows: int = 0
    approval_id: Optional[str] = None
    summary: str = ""
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: str


class ExecutionHistoryResponse(BaseModel):
    items: list[ExecutionHistoryItem]
    total: int
    page: int
    page_size: int


class AuditLogResponse(BaseModel):
    items: list[dict[str, Any]]
    total: int


class ActivityPoint(BaseModel):
    date: str
    sql: int
    etl: int


class DashboardSummaryResponse(BaseModel):
    total_sql_executions: int
    successful_queries: int
    pending_approvals_count: int
    etl_jobs_completed: int
    activity_series: list[ActivityPoint] = Field(default_factory=list)
    recent_executions: list[ExecutionHistoryItem] = Field(default_factory=list)
    pending_approvals: list[dict[str, Any]] = Field(default_factory=list)

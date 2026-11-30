from __future__ import annotations

from datetime import datetime
from typing import Any, Literal, Optional
from pydantic import BaseModel, ConfigDict, Field


ApprovalStatus = Literal[
    "PENDING",
    "APPROVED",
    "REJECTED",
    "EXPIRED",
    "EXECUTING",
    "EXECUTED",
    "FAILED",
    "UNKNOWN",
]

DecisionType = Literal["APPROVE", "REJECT"]


class ApprovalRecord(BaseModel):
    """Backend-persisted approval record with plan hash, decision MAC, and execution fencing metadata."""

    model_config = ConfigDict(extra="forbid")

    approval_id: str
    operation_id: str
    thread_id: str = ""
    schema_policy_version: str
    operation_type: Literal["INSERT", "UPDATE", "DELETE"]
    target_table: str
    normalized_sql: str
    parameters: dict[str, Any] = Field(default_factory=dict)
    plan_hash: str
    snapshot_fingerprint: str
    approved_max_rows: int = Field(ge=1)
    risk_level: Literal["LOW", "MEDIUM", "HIGH", "CRITICAL"]
    requested_by: str
    approver_id: Optional[str] = None
    decision: Optional[DecisionType] = None
    approval_decision_mac: Optional[str] = None
    auth_mode: str = "demo_unauthenticated"
    status: ApprovalStatus = "PENDING"
    created_at: datetime
    expires_at: datetime
    decided_at: Optional[datetime] = None
    used_at: Optional[datetime] = None
    idempotency_key: Optional[str] = None
    lease_expires_at: Optional[datetime] = None
    pg_txid: Optional[int] = None
    affected_rows: Optional[int] = None
    rejection_reason: str = ""
    error_details: str = ""


class ApprovalStateEvent(BaseModel):
    """Append-only HMAC-chained state-transition event for approval_state_events."""

    model_config = ConfigDict(extra="forbid")

    approval_id: str
    seq: int = Field(ge=1)
    previous_status: Optional[ApprovalStatus] = None
    new_status: ApprovalStatus
    plan_hash: str
    idempotency_key: Optional[str] = None
    event_timestamp: datetime
    previous_event_mac: str = ""
    event_mac: str


class ApprovalDecision(BaseModel):
    """Validated backend decision input (never trusts a bare boolean)."""

    model_config = ConfigDict(extra="forbid")

    approval_id: str
    decision: DecisionType
    actor_id: str = Field(..., min_length=1)
    actor_roles: list[str] = Field(default_factory=list)
    auth_mode: str = "demo_unauthenticated"
    reason: str = ""


class AuditEvent(BaseModel):
    """Durable, redacted audit log record for every mutation lifecycle event."""

    model_config = ConfigDict(extra="forbid")

    event_id: str
    operation_id: str
    approval_id: Optional[str] = None
    actor_id: str = ""
    auth_mode: str = "demo_unauthenticated"
    user_request: str = ""
    operation_type: str = ""
    target_table: str = ""
    normalized_sql: str = ""
    plan_hash: str = ""
    redacted_parameters: dict[str, Any] = Field(default_factory=dict)
    status: str
    affected_rows: int = Field(default=0, ge=0)
    success: bool = False
    error_details: str = ""
    transaction_outcome: str = ""
    created_at: datetime

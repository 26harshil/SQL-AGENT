from __future__ import annotations

from typing import Any, Literal, Optional
from pydantic import BaseModel, Field, model_validator

from backend.schemas.schema_explorer import ColumnSchema, ForeignKeyLookupOption


OperationType = Literal["INSERT", "UPDATE", "DELETE"]


class OperationDraftRequest(BaseModel):
    operation_type: OperationType
    prompt: str = Field(default="", max_length=2000)
    table_name: Optional[str] = Field(default=None, max_length=64)
    filters: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate_prompt_or_filters(self) -> "OperationDraftRequest":
        has_prompt = len(self.prompt.strip()) >= 2
        has_filters = bool(self.table_name and any(v is not None and str(v).strip() != "" for v in self.filters.values()))
        if not has_prompt and not has_filters:
            raise ValueError("Provide either a prompt (at least 2 characters) or a table_name with non-empty filters.")
        return self


class EditableField(BaseModel):
    name: str
    data_type: str
    udt_name: str
    is_nullable: bool
    has_default: bool
    column_default: Optional[str] = None
    is_primary_key: bool = False
    is_unique: bool = False
    current_value: Any = None
    proposed_value: Any = None
    foreign_key_table: Optional[str] = None
    fk_options: list[ForeignKeyLookupOption] = Field(default_factory=list)


class OperationDraftResponse(BaseModel):
    draft_id: str
    operation_type: OperationType
    target_table: str = ""
    human_explanation: str = ""
    needs_clarification: bool = False
    clarification_question: str = ""
    missing_required_columns: list[str] = Field(default_factory=list)
    existing_records: list[dict[str, Any]] = Field(default_factory=list)
    primary_key_columns: list[str] = Field(default_factory=list)
    editable_fields: list[EditableField] = Field(default_factory=list)
    all_columns: list[ColumnSchema] = Field(default_factory=list)
    fk_options_by_column: dict[str, list[ForeignKeyLookupOption]] = Field(default_factory=dict)


class OperationStageRequest(BaseModel):
    draft_id: str = Field(..., min_length=1)
    field_values: dict[str, Any] = Field(default_factory=dict)
    selected_pks: list[dict[str, Any]] = Field(default_factory=list)


class OperationPreviewResponse(BaseModel):
    operation_id: str
    thread_id: str
    approval_id: Optional[str] = None
    plan_hash: Optional[str] = None
    operation_type: OperationType
    target_table: str
    status: Literal["PENDING_APPROVAL", "BLOCKED", "ERROR"]
    normalized_sql: str = ""
    redacted_parameters: dict[str, Any] = Field(default_factory=dict)
    human_explanation: str = ""
    risk_level: str = "MEDIUM"
    affected_row_count: int = 0
    approved_max_rows: int = 0
    expires_at: Optional[str] = None
    impact_summary: str = ""
    before_after_diff: list[dict[str, Any]] = Field(default_factory=list)
    preview_records: list[dict[str, Any]] = Field(default_factory=list)
    proposed_insert_records: list[dict[str, Any]] = Field(default_factory=list)
    foreign_key_warnings: list[str] = Field(default_factory=list)
    blocked_reasons: list[str] = Field(default_factory=list)
    sql_guard_passed: bool = True
    sql_guard_reason: str = ""


class ApprovalActionRequest(BaseModel):
    approval_id: str = Field(..., min_length=1)
    plan_hash: str = Field(..., min_length=1)


class CancelActionRequest(BaseModel):
    approval_id: str = Field(..., min_length=1)
    reason: str = Field(default="Cancelled by operator in UI", max_length=500)


class OperationExecutionResponse(BaseModel):
    success: bool
    status: str
    operation_id: str
    approval_id: Optional[str] = None
    operation_type: str
    target_table: str
    affected_rows: int = 0
    returned_records: list[dict[str, Any]] = Field(default_factory=list)
    message: str = ""
    audit_reference: Optional[str] = None

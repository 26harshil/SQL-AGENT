from __future__ import annotations

from typing import Any, Literal, Optional
from pydantic import BaseModel, Field


class ChartHint(BaseModel):
    recommended: bool = False
    chart_type: Literal["bar", "line", "pie", "none"] = "none"
    x_key: Optional[str] = None
    y_keys: list[str] = Field(default_factory=list)


class SQLQueryRequest(BaseModel):
    question: str = Field(..., min_length=2, max_length=2000)
    session_id: Optional[str] = None
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=50, ge=1, le=500)


class SQLQueryResponse(BaseModel):
    execution_id: str
    question: str
    curated_question: str = ""
    generated_sql: str = ""
    normalized_sql: Optional[str] = None
    sql_guard_passed: bool = False
    sql_guard_reason: str = ""
    llm_is_safe: Literal["Yes", "No"] = "No"
    llm_comments: str = ""
    execution_status: Literal["SUCCESS", "REJECTED", "FAILED"]
    columns: list[str] = Field(default_factory=list)
    rows: list[dict[str, Any]] = Field(default_factory=list)
    row_count: int = 0
    total_rows: int = 0
    truncated: bool = False
    execution_time_ms: float = 0.0
    explanation: str = ""
    chart_hint: ChartHint = Field(default_factory=ChartHint)
    error: Optional[str] = None

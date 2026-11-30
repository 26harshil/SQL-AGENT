from __future__ import annotations

from typing import Any, Literal, Optional
from pydantic import BaseModel, Field


ETLFormat = Literal["csv", "json", "parquet"]


class ETLExtractRequest(BaseModel):
    url: str = Field(..., min_length=8, max_length=2000)
    method: Literal["GET", "POST"] = "GET"
    params: dict[str, Any] = Field(default_factory=dict)
    output_filename: str = Field(default="extracted_data", min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9_-]+$")
    output_format: ETLFormat = "csv"


class ETLTransformRequest(BaseModel):
    dataset_id: str = Field(..., min_length=1)
    prompt: str = Field(..., min_length=3, max_length=2000)
    output_filename: str = Field(default="transformed_data", min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9_-]+$")
    output_format: ETLFormat = "csv"


class ETLJobCreatedResponse(BaseModel):
    job_id: str
    job_type: Literal["EXTRACT", "TRANSFORM"]
    status: str


class DatasetInfo(BaseModel):
    dataset_id: str
    name: str
    format: str
    row_count: int
    columns: list[str]
    source_type: str
    created_at: str


class DatasetPreviewResponse(BaseModel):
    dataset_id: str
    name: str
    format: str
    columns: list[str]
    column_types: dict[str, str]
    total_rows: int
    rows: list[dict[str, Any]]


class ETLJobStatusResponse(BaseModel):
    job_id: str
    job_type: str
    status: str
    current_step: str
    generated_code: str = ""
    python_guard_passed: Optional[bool] = None
    python_guard_reason: str = ""
    sandbox_status: str = ""
    sandbox_stdout: str = ""
    before_row_count: Optional[int] = None
    after_row_count: Optional[int] = None
    output_dataset_id: Optional[str] = None
    error: Optional[str] = None
    created_at: str
    completed_at: Optional[str] = None

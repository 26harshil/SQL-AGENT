from __future__ import annotations

from typing import Any, Optional
from pydantic import BaseModel, Field


class ForeignKeyRef(BaseModel):
    constraint_name: str
    source_table: str
    source_columns: list[str]
    target_table: str
    target_columns: list[str]
    delete_rule: str
    update_rule: str


class ColumnSchema(BaseModel):
    name: str
    data_type: str
    udt_name: str
    is_nullable: bool
    has_default: bool
    column_default: Optional[str] = None
    is_generated: bool = False
    is_primary_key: bool = False
    is_unique: bool = False
    ordinal_position: int = 0
    foreign_key: Optional[ForeignKeyRef] = None


class UniqueConstraintSchema(BaseModel):
    constraint_name: str
    columns: list[str]


class TriggerSchema(BaseModel):
    trigger_name: str
    enabled_mode: str


class TableSummary(BaseModel):
    name: str
    schema_name: str = "public"
    column_count: int
    primary_keys: list[str]
    foreign_key_count: int
    has_enabled_triggers: bool = False


class TableDetailResponse(BaseModel):
    name: str
    schema_name: str = "public"
    columns: list[ColumnSchema]
    primary_keys: list[str]
    unique_constraints: list[UniqueConstraintSchema]
    foreign_keys: list[ForeignKeyRef]
    referenced_by: list[ForeignKeyRef]
    enabled_triggers: list[TriggerSchema]
    sample_rows: list[dict[str, Any]] = Field(default_factory=list)


class SchemaListResponse(BaseModel):
    schemas: list[str]


class TableSummaryListResponse(BaseModel):
    schema_name: str
    tables: list[TableSummary]


class ForeignKeyLookupOption(BaseModel):
    value: Any
    label: str


class ForeignKeyLookupResponse(BaseModel):
    table_name: str
    options: list[ForeignKeyLookupOption]

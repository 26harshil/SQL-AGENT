from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from backend.dependencies.auth import ActorContext, require_roles
from backend.schemas.schema_explorer import (
    ForeignKeyLookupResponse,
    SchemaListResponse,
    TableDetailResponse,
    TableSummaryListResponse,
)
from backend.services.schema_service import SchemaService

router = APIRouter(prefix="/schema", tags=["Database Schema"])


@router.get("", response_model=SchemaListResponse)
def list_schemas(
    _actor: ActorContext = Depends(require_roles("db_reader", "db_writer", "db_approver", "db_admin")),
) -> SchemaListResponse:
    return SchemaListResponse(schemas=SchemaService().list_schemas())


@router.get("/tables", response_model=TableSummaryListResponse)
def list_tables(
    schema: str = Query(default="public", min_length=1, max_length=64),
    _actor: ActorContext = Depends(require_roles("db_reader", "db_writer", "db_approver", "db_admin")),
) -> TableSummaryListResponse:
    return TableSummaryListResponse(
        schema_name=schema,
        tables=SchemaService().list_tables(schema_name=schema),
    )


@router.get("/tables/{table_name}", response_model=TableDetailResponse)
def get_table_detail(
    table_name: str,
    schema: str = Query(default="public", min_length=1, max_length=64),
    include_sample: bool = Query(default=True),
    _actor: ActorContext = Depends(require_roles("db_reader", "db_writer", "db_approver", "db_admin")),
) -> TableDetailResponse:
    return SchemaService().get_table_detail(
        table_name=table_name,
        schema_name=schema,
        include_sample=include_sample,
    )


@router.get("/tables/{table_name}/lookup", response_model=ForeignKeyLookupResponse)
def lookup_fk_options(
    table_name: str,
    schema: str = Query(default="public", min_length=1, max_length=64),
    q: str = Query(default="", max_length=100),
    limit: int = Query(default=25, ge=1, le=100),
    _actor: ActorContext = Depends(require_roles("db_reader", "db_writer", "db_approver", "db_admin")),
) -> ForeignKeyLookupResponse:
    options = SchemaService().lookup_fk_options(
        table_name=table_name,
        schema_name=schema,
        search=q,
        limit=limit,
    )
    return ForeignKeyLookupResponse(table_name=table_name, options=options)

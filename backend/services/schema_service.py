from __future__ import annotations

from typing import Any

from backend.schemas.schema_explorer import (
    ColumnSchema,
    ForeignKeyLookupOption,
    ForeignKeyRef,
    TableDetailResponse,
    TableSummary,
    TriggerSchema,
    UniqueConstraintSchema,
)
from utils.database import DatabaseUtil


class SchemaService:
    """Live PostgreSQL metadata explorer backed by DatabaseUtil (read-only role)."""

    def __init__(self, db_util: DatabaseUtil | None = None):
        self.db_util = db_util or DatabaseUtil()

    def list_schemas(self) -> list[str]:
        return self.db_util.list_schemas()

    def list_tables(self, schema_name: str = "public") -> list[TableSummary]:
        meta = self.db_util.get_mutation_metadata(schema_name)
        tables_dict: dict[str, Any] = meta.get("tables", {})
        summaries: list[TableSummary] = []
        for tbl_name, info in sorted(tables_dict.items()):
            summaries.append(
                TableSummary(
                    name=tbl_name,
                    schema_name=schema_name,
                    column_count=len(info.get("columns", {})),
                    primary_keys=list(info.get("primary_keys", [])),
                    foreign_key_count=len(info.get("foreign_keys", [])),
                    has_enabled_triggers=bool(info.get("enabled_triggers")),
                )
            )
        return summaries

    def get_table_detail(
        self,
        table_name: str,
        schema_name: str = "public",
        include_sample: bool = True,
        metadata: dict[str, Any] | None = None,
    ) -> TableDetailResponse:
        meta = metadata if metadata is not None else self.db_util.get_mutation_metadata(schema_name)
        t_key = table_name.lower()
        t_info = meta.get("tables", {}).get(t_key)
        if not t_info:
            raise ValueError(f"Table '{schema_name}.{table_name}' not found.")

        pk_set = set(t_info.get("primary_keys", []))
        unique_single_cols = {
            uq["columns"][0]
            for uq in (t_info.get("unique_constraints") or [])
            if len(uq.get("columns", [])) == 1
        }
        fk_by_col: dict[str, ForeignKeyRef] = {}
        fks: list[ForeignKeyRef] = []
        for fk in t_info.get("foreign_keys", []):
            ref = ForeignKeyRef(
                constraint_name=fk["constraint_name"],
                source_table=fk["source_table"],
                source_columns=fk["source_columns"],
                target_table=fk["target_table"],
                target_columns=fk["target_columns"],
                delete_rule=fk["delete_rule"],
                update_rule=fk["update_rule"],
            )
            fks.append(ref)
            if len(ref.source_columns) == 1:
                fk_by_col[ref.source_columns[0]] = ref

        ref_by = [
            ForeignKeyRef(
                constraint_name=fk["constraint_name"],
                source_table=fk["source_table"],
                source_columns=fk["source_columns"],
                target_table=fk["target_table"],
                target_columns=fk["target_columns"],
                delete_rule=fk["delete_rule"],
                update_rule=fk["update_rule"],
            )
            for fk in t_info.get("referenced_by", [])
        ]

        columns: list[ColumnSchema] = []
        for col_name, c_meta in sorted(
            t_info.get("columns", {}).items(),
            key=lambda item: item[1].get("ordinal_position", 0),
        ):
            columns.append(
                ColumnSchema(
                    name=col_name,
                    data_type=c_meta["data_type"],
                    udt_name=c_meta["udt_name"],
                    is_nullable=bool(c_meta["is_nullable"]),
                    has_default=c_meta.get("column_default") is not None,
                    column_default=c_meta.get("column_default"),
                    is_generated=bool(c_meta.get("is_generated", False)),
                    is_primary_key=col_name in pk_set,
                    is_unique=(col_name in pk_set or col_name in unique_single_cols),
                    ordinal_position=int(c_meta.get("ordinal_position", 0)),
                    foreign_key=fk_by_col.get(col_name),
                )
            )

        sample_rows: list[dict[str, Any]] = []
        if include_sample:
            sample_rows = self.db_util.get_table_sample(t_key, schema_name=schema_name, limit=25).get("rows", [])

        return TableDetailResponse(
            name=t_key,
            schema_name=schema_name,
            columns=columns,
            primary_keys=list(t_info.get("primary_keys", [])),
            unique_constraints=[
                UniqueConstraintSchema(constraint_name=uq["constraint_name"], columns=uq["columns"])
                for uq in t_info.get("unique_constraints", [])
            ],
            foreign_keys=fks,
            referenced_by=ref_by,
            enabled_triggers=[
                TriggerSchema(trigger_name=tr["trigger_name"], enabled_mode=tr["enabled_mode"])
                for tr in t_info.get("enabled_triggers", [])
            ],
            sample_rows=sample_rows,
        )

    def lookup_fk_options(
        self,
        table_name: str,
        schema_name: str = "public",
        search: str = "",
        limit: int = 25,
    ) -> list[ForeignKeyLookupOption]:
        raw = self.db_util.lookup_fk_options(table_name, schema_name=schema_name, search=search, limit=limit)
        return [ForeignKeyLookupOption(value=item["value"], label=item["label"]) for item in raw]

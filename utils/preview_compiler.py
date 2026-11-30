from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

import sqlglot
from sqlglot import exp


@dataclass
class CompiledPreviewPlan:
    """Deterministic SQL queries compiled strictly from a validated mutation AST."""

    operation_type: str
    target_table: str
    target_alias: str
    target_pk_cols: list[str]
    source_tables: list[dict[str, Any]] = field(default_factory=list)
    bounded_count_sql: Optional[str] = None
    distinct_count_sql: Optional[str] = None
    duplicate_match_sql: Optional[str] = None
    snapshot_sql: Optional[str] = None
    projected_count_sql: Optional[str] = None
    projected_preview_sql: Optional[str] = None
    proposed_insert_records: list[dict[str, Any]] = field(default_factory=list)
    uses_join: bool = False


class PreviewCompiler:
    """
    Deterministic AST-to-SELECT compiler for impact previews and in-transaction
    snapshot revalidation. Never uses LLM-supplied preview SQL.
    """

    @staticmethod
    def _table_pk_cols(table_name: str, tables_meta: dict[str, Any]) -> list[str]:
        t_meta = tables_meta.get(table_name, {})
        pks = t_meta.get("primary_keys") or []
        if pks:
            return list(pks)
        fallback = {
            "users": ["user_id"],
            "vehicles": ["vehicle_id"],
            "rides": ["ride_id"],
            "payments": ["payment_id"],
            "ratings": ["rating_id"],
        }
        return fallback.get(table_name, [])

    @staticmethod
    def _collect_from_and_joins(
        statement: exp.Expression,
        target_table: str,
        target_alias: str,
        tables_meta: dict[str, Any],
    ) -> tuple[str, list[dict[str, Any]]]:
        """
        Build deterministic FROM + JOIN SQL fragment and metadata for all
        source tables participating in UPDATE FROM or DELETE USING.
        """
        from_parts = [f"public.{target_table} AS {target_alias}"]
        source_infos: list[dict[str, Any]] = []

        if isinstance(statement, exp.Update):
            from_node = statement.args.get("from_")
            if from_node is not None:
                if isinstance(from_node.this, exp.Table):
                    src_tbl = from_node.this.name.lower()
                    src_alias = (from_node.this.alias or src_tbl).lower()
                    from_parts.append(f"CROSS JOIN public.{src_tbl} AS {src_alias}")
                    source_infos.append(
                        {
                            "table": src_tbl,
                            "alias": src_alias,
                            "pk_cols": PreviewCompiler._table_pk_cols(src_tbl, tables_meta),
                        }
                    )
                for j in from_node.find_all(exp.Join):
                    from_parts.append(j.sql(dialect="postgres"))
                    if isinstance(j.this, exp.Table):
                        src_tbl = j.this.name.lower()
                        src_alias = (j.this.alias or src_tbl).lower()
                        source_infos.append(
                            {
                                "table": src_tbl,
                                "alias": src_alias,
                                "pk_cols": PreviewCompiler._table_pk_cols(src_tbl, tables_meta),
                            }
                        )
                # sqlglot also places joins on from_node.this or statement.args['joins']
                for j in statement.args.get("joins") or []:
                    from_parts.append(j.sql(dialect="postgres"))
                    if isinstance(j.this, exp.Table):
                        src_tbl = j.this.name.lower()
                        src_alias = (j.this.alias or src_tbl).lower()
                        source_infos.append(
                            {
                                "table": src_tbl,
                                "alias": src_alias,
                                "pk_cols": PreviewCompiler._table_pk_cols(src_tbl, tables_meta),
                            }
                        )

        elif isinstance(statement, exp.Delete):
            using_items = statement.args.get("using") or []
            if not isinstance(using_items, list):
                using_items = [using_items]
            for u_item in using_items:
                if isinstance(u_item, exp.Table):
                    src_tbl = u_item.name.lower()
                    src_alias = (u_item.alias or src_tbl).lower()
                    from_parts.append(f"CROSS JOIN public.{src_tbl} AS {src_alias}")
                    source_infos.append(
                        {
                            "table": src_tbl,
                            "alias": src_alias,
                            "pk_cols": PreviewCompiler._table_pk_cols(src_tbl, tables_meta),
                        }
                    )
                for j in u_item.find_all(exp.Join):
                    from_parts.append(j.sql(dialect="postgres"))
                    if isinstance(j.this, exp.Table):
                        src_tbl = j.this.name.lower()
                        src_alias = (j.this.alias or src_tbl).lower()
                        source_infos.append(
                            {
                                "table": src_tbl,
                                "alias": src_alias,
                                "pk_cols": PreviewCompiler._table_pk_cols(src_tbl, tables_meta),
                            }
                        )
            for j in statement.args.get("joins") or []:
                from_parts.append(j.sql(dialect="postgres"))
                if isinstance(j.this, exp.Table):
                    src_tbl = j.this.name.lower()
                    src_alias = (j.this.alias or src_tbl).lower()
                    source_infos.append(
                        {
                            "table": src_tbl,
                            "alias": src_alias,
                            "pk_cols": PreviewCompiler._table_pk_cols(src_tbl, tables_meta),
                        }
                    )

        # Deduplicate source_infos preserving order
        dedup_sources: list[dict[str, Any]] = []
        seen_aliases: set[str] = set()
        for s in source_infos:
            if s["alias"] not in seen_aliases:
                seen_aliases.add(s["alias"])
                dedup_sources.append(s)

        return " ".join(from_parts), dedup_sources

    @staticmethod
    def _qualify_unqualified_columns(expr: exp.Expression, default_alias: str) -> exp.Expression:
        cloned = expr.copy()
        for col in cloned.find_all(exp.Column):
            if not col.table:
                col.set("table", exp.to_identifier(default_alias))
        return cloned

    @classmethod
    def compile(
        cls,
        normalized_sql: str,
        parameters: dict[str, Any],
        schema_metadata: dict[str, Any],
        max_rows: int,
        preview_limit: int = 100,
    ) -> CompiledPreviewPlan:
        """Compile deterministic read-only queries strictly from validated AST."""
        statement = sqlglot.parse_one(normalized_sql, read="postgres")
        tables_meta = schema_metadata.get("tables", {})

        if isinstance(statement, exp.Update):
            target_tbl = statement.this.name.lower()
            target_alias = (statement.this.alias or target_tbl).lower()
            pk_cols = cls._table_pk_cols(target_tbl, tables_meta)
            from_clause, source_infos = cls._collect_from_and_joins(
                statement, target_tbl, target_alias, tables_meta
            )
            where_node = statement.args.get("where")
            where_sql = f"WHERE {cls._qualify_unqualified_columns(where_node.this, target_alias).sql(dialect='postgres')}"

            pk_exprs = [f"{target_alias}.{pk}" for pk in pk_cols]
            distinct_pk_expr = pk_exprs[0] if len(pk_exprs) == 1 else f"({', '.join(pk_exprs)})"

            # 1. Bounded cap check (stops scanning at max_rows + 1 distinct targets)
            bounded_count_sql = (
                f"SELECT COUNT(*) FROM ("
                f"SELECT DISTINCT {', '.join(pk_exprs)} FROM {from_clause} {where_sql} LIMIT {max_rows + 1}"
                f") AS _bounded_targets"
            )
            distinct_count_sql = (
                f"SELECT COUNT(DISTINCT {distinct_pk_expr}) AS distinct_targets, COUNT(*) AS raw_matches "
                f"FROM {from_clause} {where_sql}"
            )

            # 2. Ambiguity check for UPDATE FROM (GROUP BY target_pk HAVING COUNT(*) > 1)
            duplicate_match_sql = None
            if source_infos:
                duplicate_match_sql = (
                    f"SELECT {', '.join(pk_exprs)}, COUNT(*) AS source_matches "
                    f"FROM {from_clause} {where_sql} "
                    f"GROUP BY {', '.join(pk_exprs)} HAVING COUNT(*) > 1 LIMIT 1"
                )

            # 3. Deterministic target + source snapshot + before/after projection
            target_cols = list((tables_meta.get(target_tbl, {}).get("columns") or {}).keys())
            if not target_cols:
                target_cols = list(pk_cols)
            select_items: list[str] = [f"{target_alias}.{pk} AS __pk_{pk}" for pk in pk_cols]
            for c in target_cols:
                select_items.append(f"{target_alias}.{c} AS __before_{c}")

            for assign in statement.expressions or []:
                col_name = assign.this.name.lower()
                rhs = cls._qualify_unqualified_columns(assign.expression, target_alias)
                select_items.append(f"({rhs.sql(dialect='postgres')}) AS __after_{col_name}")

            for src in source_infos:
                s_alias = src["alias"]
                s_cols = list((tables_meta.get(src["table"], {}).get("columns") or {}).keys())
                s_pks = src["pk_cols"] or s_cols[:1]
                for spk in s_pks:
                    select_items.append(f"{s_alias}.{spk} AS __src_{s_alias}_{spk}")
                for sc in s_cols:
                    if sc not in s_pks:
                        select_items.append(f"{s_alias}.{sc} AS __src_{s_alias}_{sc}")

            order_cols = list(pk_exprs)
            for src in source_infos:
                for spk in src["pk_cols"]:
                    order_cols.append(f"{src['alias']}.{spk}")

            snapshot_sql = (
                f"SELECT {', '.join(select_items)} FROM {from_clause} {where_sql} "
                f"ORDER BY {', '.join(order_cols)} LIMIT {max_rows + 1}"
            )

            return CompiledPreviewPlan(
                operation_type="UPDATE",
                target_table=target_tbl,
                target_alias=target_alias,
                target_pk_cols=pk_cols,
                source_tables=source_infos,
                bounded_count_sql=bounded_count_sql,
                distinct_count_sql=distinct_count_sql,
                duplicate_match_sql=duplicate_match_sql,
                snapshot_sql=snapshot_sql,
                uses_join=bool(source_infos),
            )

        if isinstance(statement, exp.Delete):
            target_tbl = statement.this.name.lower()
            target_alias = (statement.this.alias or target_tbl).lower()
            pk_cols = cls._table_pk_cols(target_tbl, tables_meta)
            from_clause, source_infos = cls._collect_from_and_joins(
                statement, target_tbl, target_alias, tables_meta
            )
            where_node = statement.args.get("where")
            where_sql = f"WHERE {cls._qualify_unqualified_columns(where_node.this, target_alias).sql(dialect='postgres')}"

            pk_exprs = [f"{target_alias}.{pk}" for pk in pk_cols]
            distinct_pk_expr = pk_exprs[0] if len(pk_exprs) == 1 else f"({', '.join(pk_exprs)})"

            bounded_count_sql = (
                f"SELECT COUNT(*) FROM ("
                f"SELECT DISTINCT {', '.join(pk_exprs)} FROM {from_clause} {where_sql} LIMIT {max_rows + 1}"
                f") AS _bounded_targets"
            )
            distinct_count_sql = (
                f"SELECT COUNT(DISTINCT {distinct_pk_expr}) AS distinct_targets, COUNT(*) AS raw_matches "
                f"FROM {from_clause} {where_sql}"
            )

            target_cols = list((tables_meta.get(target_tbl, {}).get("columns") or {}).keys()) or list(pk_cols)
            select_items = [f"{target_alias}.{pk} AS __pk_{pk}" for pk in pk_cols]
            for c in target_cols:
                select_items.append(f"{target_alias}.{c} AS __before_{c}")

            for src in source_infos:
                s_alias = src["alias"]
                s_cols = list((tables_meta.get(src["table"], {}).get("columns") or {}).keys())
                s_pks = src["pk_cols"] or s_cols[:1]
                for spk in s_pks:
                    select_items.append(f"{s_alias}.{spk} AS __src_{s_alias}_{spk}")
                for sc in s_cols:
                    if sc not in s_pks:
                        select_items.append(f"{s_alias}.{sc} AS __src_{s_alias}_{sc}")

            order_cols = list(pk_exprs)
            for src in source_infos:
                for spk in src["pk_cols"]:
                    order_cols.append(f"{src['alias']}.{spk}")

            snapshot_sql = (
                f"SELECT {', '.join(select_items)} FROM {from_clause} {where_sql} "
                f"ORDER BY {', '.join(order_cols)} LIMIT {max_rows + 1}"
            )

            return CompiledPreviewPlan(
                operation_type="DELETE",
                target_table=target_tbl,
                target_alias=target_alias,
                target_pk_cols=pk_cols,
                source_tables=source_infos,
                bounded_count_sql=bounded_count_sql,
                distinct_count_sql=distinct_count_sql,
                snapshot_sql=snapshot_sql,
                uses_join=bool(source_infos),
            )

        if isinstance(statement, exp.Insert):
            schema_node = statement.this
            target_tbl = schema_node.this.name.lower()
            pk_cols = cls._table_pk_cols(target_tbl, tables_meta)
            insert_cols = [c.name.lower() for c in schema_node.expressions]
            source_expr = statement.args.get("expression")

            if isinstance(source_expr, exp.Values):
                proposed: list[dict[str, Any]] = []
                for tup in source_expr.expressions or []:
                    row_dict: dict[str, Any] = {}
                    for col_name, val_node in zip(insert_cols, tup.expressions or []):
                        if isinstance(val_node, exp.Null):
                            row_dict[col_name] = None
                        elif isinstance(val_node, exp.Cast) and isinstance(val_node.this, exp.Placeholder):
                            ph_name = val_node.this.this.name
                            row_dict[col_name] = parameters.get(ph_name)
                        elif isinstance(val_node, exp.Placeholder):
                            ph_name = val_node.this.name
                            row_dict[col_name] = parameters.get(ph_name)
                        else:
                            row_dict[col_name] = val_node.sql(dialect="postgres")
                    proposed.append(row_dict)

                return CompiledPreviewPlan(
                    operation_type="INSERT",
                    target_table=target_tbl,
                    target_alias=target_tbl,
                    target_pk_cols=pk_cols,
                    proposed_insert_records=proposed,
                    uses_join=False,
                )

            if isinstance(source_expr, exp.Select):
                select_sql = source_expr.sql(dialect="postgres")
                projected_count_sql = (
                    f"SELECT COUNT(*) FROM ({select_sql} LIMIT {max_rows + 1}) AS _projected_insert_rows"
                )
                # Build named projection columns matching insert_cols
                inner_projs = list(source_expr.expressions or [])
                named_cols = [
                    f"({p.sql(dialect='postgres')}) AS {col_name}"
                    for p, col_name in zip(inner_projs, insert_cols)
                ]
                projected_select = source_expr.copy()
                projected_select.set(
                    "expressions",
                    [sqlglot.parse_one(item, read="postgres") for item in named_cols],
                )
                projected_preview_sql = (
                    f"SELECT * FROM ({projected_select.sql(dialect='postgres')}) AS _proj LIMIT {min(preview_limit, max_rows) + 1}"
                )

                # Underlying source-table info for source fingerprinting
                src_infos: list[dict[str, Any]] = []
                seen_src: set[str] = set()
                for tbl in source_expr.find_all(exp.Table):
                    t_name = tbl.name.lower()
                    t_alias = (tbl.alias or t_name).lower()
                    if t_alias not in seen_src:
                        seen_src.add(t_alias)
                        src_infos.append(
                            {
                                "table": t_name,
                                "alias": t_alias,
                                "pk_cols": cls._table_pk_cols(t_name, tables_meta),
                            }
                        )

                return CompiledPreviewPlan(
                    operation_type="INSERT",
                    target_table=target_tbl,
                    target_alias=target_tbl,
                    target_pk_cols=pk_cols,
                    source_tables=src_infos,
                    projected_count_sql=projected_count_sql,
                    projected_preview_sql=projected_preview_sql,
                    uses_join=any(True for _ in source_expr.find_all(exp.Join)),
                )

        raise ValueError(f"Unsupported statement type for PreviewCompiler: {type(statement).__name__}")

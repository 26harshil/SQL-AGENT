from __future__ import annotations

import os
from typing import Any, Callable, Optional

from models.operation_schema import DatabaseOperationPlan, ImpactAnalysisResult, SQLValidationResult
from utils.canonical import canonical_sha256
from utils.database import get_reader_connection
from utils.preview_compiler import CompiledPreviewPlan, PreviewCompiler


MAX_PREVIEW_ROWS = 100
UNSUPPORTED_FK_RULES = {"CASCADE", "SET NULL", "SET DEFAULT"}


def get_backend_max_affected_rows() -> int:
    try:
        val = int(os.getenv("MAX_AFFECTED_ROWS", "100"))
    except ValueError:
        val = 100
    return max(1, min(val, 500))


def _check_side_effect_gates(
    operation_type: str,
    target_table: str,
    touched_columns: list[str],
    schema_metadata: dict[str, Any],
) -> list[str]:
    """
    Hard gate rejecting enabled user-defined triggers, deferrable/initially deferred FKs,
    and cascading FK actions (CASCADE, SET NULL, SET DEFAULT).
    """
    reasons: list[str] = []
    tables_meta = schema_metadata.get("tables", {})
    t_meta = tables_meta.get(target_table, {})

    # 1. Reject enabled user-defined triggers
    enabled_triggers = t_meta.get("enabled_triggers") or []
    if enabled_triggers:
        trig_names = [t["trigger_name"] for t in enabled_triggers]
        reasons.append(
            f"Mutations on table '{target_table}' are blocked because enabled user-defined triggers exist: {trig_names}"
        )

    # 2. Reject deferrable/initially deferred FKs on target relationships
    for fk in t_meta.get("foreign_keys") or []:
        if fk.get("condeferrable") or fk.get("condeferred"):
            reasons.append(
                f"Deferrable/deferred FK constraint '{fk['constraint_name']}' on '{target_table}' is unsupported in v1."
            )

    for child_fk in t_meta.get("referenced_by") or []:
        if child_fk.get("condeferrable") or child_fk.get("condeferred"):
            reasons.append(
                f"Deferrable/deferred child FK '{child_fk['constraint_name']}' referencing '{target_table}' is unsupported in v1."
            )
        if operation_type == "DELETE" and child_fk.get("delete_rule") in UNSUPPORTED_FK_RULES:
            reasons.append(
                f"DELETE on '{target_table}' blocked: child FK '{child_fk['constraint_name']}' on "
                f"'{child_fk['source_table']}' has unsupported ON DELETE {child_fk['delete_rule']} action."
            )
        if operation_type == "UPDATE" and child_fk.get("update_rule") in UNSUPPORTED_FK_RULES:
            referenced_cols = set(child_fk.get("target_columns") or [])
            if referenced_cols.intersection(set(touched_columns)):
                reasons.append(
                    f"UPDATE on '{target_table}' blocked: child FK '{child_fk['constraint_name']}' on "
                    f"'{child_fk['source_table']}' has unsupported ON UPDATE {child_fk['update_rule']} action."
                )

    return reasons


def _compute_risk_level(
    operation_type: str,
    target_table: str,
    affected_rows: int,
    exceeds_limit: bool,
    blocked_reasons: list[str],
    touched_columns: list[str],
) -> str:
    if blocked_reasons or exceeds_limit:
        return "CRITICAL"
    if operation_type == "DELETE":
        return "HIGH" if affected_rows > 0 else "MEDIUM"
    if affected_rows > 25:
        return "HIGH"
    if operation_type == "UPDATE" and (
        set(touched_columns) & {"amount", "fare", "surge_multiplier", "payment_status"}
        or target_table == "payments"
    ):
        return "MEDIUM" if affected_rows <= 5 else "HIGH"
    if affected_rows <= 5:
        return "LOW"
    return "MEDIUM"


class ImpactAnalyzer:
    """Deterministic AST-compiled pre-mutation impact analyzer using reader-only connection."""

    def __init__(self, conn_factory: Callable[[], Any] = get_reader_connection):
        self.conn_factory = conn_factory

    def analyze(
        self,
        plan: DatabaseOperationPlan,
        validation: SQLValidationResult,
        schema_metadata: dict[str, Any],
    ) -> ImpactAnalysisResult:
        if not validation.is_safe or not validation.normalized_sql:
            raise ValueError(f"Cannot analyze unvalidated SQL: {validation.reason}")

        max_rows = get_backend_max_affected_rows()
        op_type = plan.operation_type
        target_table = validation.target_table or plan.target_table.lower()

        blocked_reasons = _check_side_effect_gates(
            op_type, target_table, validation.touched_columns, schema_metadata
        )

        compiled: CompiledPreviewPlan = PreviewCompiler.compile(
            normalized_sql=validation.normalized_sql,
            parameters=plan.parameters,
            schema_metadata=schema_metadata,
            max_rows=max_rows,
            preview_limit=MAX_PREVIEW_ROWS,
        )

        conn = self.conn_factory()
        try:
            with conn.cursor() as cur:
                cur.execute("SET TRANSACTION READ ONLY;")
                cur.execute("SET LOCAL statement_timeout = '10s';")
                cur.execute("SET LOCAL search_path = pg_catalog, public;")

                if op_type in ("UPDATE", "DELETE"):
                    return self._analyze_update_or_delete(
                        cur, plan, validation, compiled, schema_metadata, max_rows, blocked_reasons
                    )
                return self._analyze_insert(
                    cur, plan, validation, compiled, schema_metadata, max_rows, blocked_reasons
                )
        finally:
            conn.rollback()
            conn.close()

    def _analyze_update_or_delete(
        self,
        cur: Any,
        plan: DatabaseOperationPlan,
        validation: SQLValidationResult,
        compiled: CompiledPreviewPlan,
        schema_metadata: dict[str, Any],
        max_rows: int,
        blocked_reasons: list[str],
    ) -> ImpactAnalysisResult:
        params = plan.parameters
        target_table = compiled.target_table
        pk_cols = compiled.target_pk_cols

        # 1. Duplicate source-match gate for UPDATE ... FROM
        if compiled.duplicate_match_sql:
            cur.execute(compiled.duplicate_match_sql, params)
            dup_row = cur.fetchone()
            if dup_row is not None:
                blocked_reasons.append(
                    f"Ambiguous UPDATE FROM rejected: target PK {dup_row[:-1]} matched {dup_row[-1]} source rows."
                )

        # 2. Bounded count check (stops scanning at max_rows + 1)
        cur.execute(compiled.bounded_count_sql, params)
        bounded_count = int(cur.fetchone()[0])
        exceeds_limit = bounded_count > max_rows
        if exceeds_limit:
            blocked_reasons.append(
                f"Operation affects more than backend MAX_AFFECTED_ROWS ({max_rows}); aborted before approval."
            )

        distinct_targets = bounded_count
        if not exceeds_limit and compiled.distinct_count_sql:
            cur.execute(compiled.distinct_count_sql, params)
            distinct_targets, _raw = cur.fetchone()
            distinct_targets = int(distinct_targets)

        # 3. Deterministic target + source snapshot + before/after diff
        cur.execute(compiled.snapshot_sql, params)
        col_names = [d[0] for d in cur.description]
        rows = cur.fetchmany(max_rows + 1)

        if len(rows) > max_rows and not exceeds_limit and not compiled.source_tables:
            exceeds_limit = True
            blocked_reasons.append(f"Affected rows exceed MAX_AFFECTED_ROWS ({max_rows}).")

        preview_records: list[dict[str, Any]] = []
        before_after_diff: list[dict[str, Any]] = []
        source_snapshots: list[dict[str, Any]] = []
        affected_pks: list[Any] = []
        seen_pks: set[Any] = set()
        fp_rows: list[dict[str, Any]] = []

        for idx, r in enumerate(rows[:max_rows]):
            row_map = dict(zip(col_names, r))
            pk_tuple = tuple(row_map[f"__pk_{pk}"] for pk in pk_cols)
            pk_val = pk_tuple[0] if len(pk_tuple) == 1 else list(pk_tuple)

            before_obj = {
                k[len("__before_"):]: v
                for k, v in row_map.items()
                if k.startswith("__before_")
            }
            after_obj = dict(before_obj)
            for k, v in row_map.items():
                if k.startswith("__after_"):
                    after_obj[k[len("__after_"):]] = v

            src_obj = {
                k[len("__src_"):]: v
                for k, v in row_map.items()
                if k.startswith("__src_")
            }

            fp_rows.append({"pk": pk_val, "before": before_obj, "src": src_obj})

            if idx < MAX_PREVIEW_ROWS:
                if pk_tuple not in seen_pks:
                    seen_pks.add(pk_tuple)
                    affected_pks.append(pk_val)
                if src_obj:
                    source_snapshots.append(src_obj)
                if plan.operation_type == "UPDATE":
                    changed_fields = {
                        col: {"before": before_obj.get(col), "after": after_obj.get(col)}
                        for col in after_obj
                        if before_obj.get(col) != after_obj.get(col)
                    }
                    before_after_diff.append(
                        {"primary_key": pk_val, "before": before_obj, "after": after_obj, "changes": changed_fields}
                    )
                preview_records.append(before_obj)

        # 4. Child FK blocking dependency check for DELETE (composite-aware across all referencing child tables)
        fk_warnings: list[str] = []
        if plan.operation_type == "DELETE" and affected_pks:
            t_meta = schema_metadata.get("tables", {}).get(target_table, {})
            for child_fk in t_meta.get("referenced_by") or []:
                c_tbl = child_fk["source_table"]
                c_cols = child_fk["source_columns"]
                t_cols = child_fk["target_columns"]
                if child_fk.get("delete_rule") in UNSUPPORTED_FK_RULES:
                    continue
                # Extract target column tuples from previewed rows (bounded <= max_rows)
                parent_tuples = []
                for rec in preview_records:
                    parent_tuples.append(tuple(rec[tc] for tc in t_cols))
                if not parent_tuples:
                    continue
                if len(c_cols) == 1:
                    vals = [t[0] for t in parent_tuples]
                    cur.execute(
                        f"SELECT COUNT(*) FROM public.{c_tbl} WHERE {c_cols[0]} = ANY(%s)",
                        (vals,),
                    )
                else:
                    placeholders = ", ".join(["(" + ", ".join(["%s"] * len(c_cols)) + ")"] * len(parent_tuples))
                    flat_vals = [v for tup in parent_tuples for v in tup]
                    cur.execute(
                        f"SELECT COUNT(*) FROM public.{c_tbl} WHERE ({', '.join(c_cols)}) IN ({placeholders})",
                        flat_vals,
                    )
                child_cnt = int(cur.fetchone()[0])
                if child_cnt > 0:
                    msg = (
                        f"Foreign-key dependency: {child_cnt} row(s) in '{c_tbl}' reference these "
                        f"'{target_table}' record(s) via {child_fk['constraint_name']} (ON DELETE {child_fk['delete_rule']}); "
                        f"DELETE will be blocked by PostgreSQL unless child rows are removed first."
                    )
                    fk_warnings.append(msg)
                    blocked_reasons.append(msg)

        snapshot_fp = canonical_sha256(
            {
                "operation": plan.operation_type,
                "target_table": target_table,
                "distinct_targets": distinct_targets,
                "rows": fp_rows,
            }
        )

        risk_level = _compute_risk_level(
            plan.operation_type,
            target_table,
            distinct_targets,
            exceeds_limit,
            blocked_reasons,
            validation.touched_columns,
        )

        return ImpactAnalysisResult(
            operation_type=plan.operation_type,
            target_table=target_table,
            primary_key_columns=pk_cols,
            affected_row_count=distinct_targets,
            distinct_target_pk_count=distinct_targets,
            affected_primary_keys=affected_pks,
            preview_columns=list(preview_records[0].keys()) if preview_records else [],
            preview_records=preview_records,
            source_row_snapshots=source_snapshots,
            before_after_diff=before_after_diff,
            foreign_key_warnings=fk_warnings,
            blocked_reasons=blocked_reasons,
            risk_level=risk_level,
            exceeds_row_limit=exceeds_limit,
            max_allowed_rows=max_rows,
            snapshot_fingerprint=snapshot_fp,
            sample_truncated=distinct_targets > MAX_PREVIEW_ROWS,
            summary=(
                f"{plan.operation_type} on '{target_table}' targets {distinct_targets} row(s). "
                + (f"Blocked: {'; '.join(blocked_reasons)}" if blocked_reasons else "Ready for human review.")
            ),
        )

    def _analyze_insert(
        self,
        cur: Any,
        plan: DatabaseOperationPlan,
        validation: SQLValidationResult,
        compiled: CompiledPreviewPlan,
        schema_metadata: dict[str, Any],
        max_rows: int,
        blocked_reasons: list[str],
    ) -> ImpactAnalysisResult:
        target_table = compiled.target_table
        t_meta = schema_metadata.get("tables", {}).get(target_table, {})
        pk_cols = compiled.target_pk_cols
        params = plan.parameters

        existing_conflicts: list[str] = []
        missing_fk_parents: list[str] = []

        if compiled.projected_count_sql:
            # INSERT ... SELECT: count projected output rows (incl. JOIN fan-out)
            cur.execute(compiled.projected_count_sql, params)
            projected_count = int(cur.fetchone()[0])
            exceeds_limit = projected_count > max_rows
            if exceeds_limit:
                blocked_reasons.append(
                    f"INSERT SELECT projected output exceeds MAX_AFFECTED_ROWS ({max_rows})."
                )
            cur.execute(compiled.projected_preview_sql, params)
            cols = [d[0] for d in cur.description]
            proj_rows = [dict(zip(cols, r)) for r in cur.fetchmany(MAX_PREVIEW_ROWS)]
            proposed_records = proj_rows
            affected_count = projected_count
        else:
            # INSERT ... VALUES: clearly separated proposed_insert_records
            proposed_records = compiled.proposed_insert_records
            affected_count = len(proposed_records)
            exceeds_limit = affected_count > max_rows
            if exceeds_limit:
                blocked_reasons.append(f"INSERT VALUES row count ({affected_count}) exceeds MAX_AFFECTED_ROWS ({max_rows}).")

        # Validate PK / UNIQUE conflicts & FK parent existence against live DB (never altering proposed_insert_records)
        unique_sets: list[tuple[str, list[str]]] = []
        if pk_cols and all(all(pk in rec and rec[pk] is not None for pk in pk_cols) for rec in proposed_records):
            unique_sets.append(("PRIMARY KEY", pk_cols))
        for uq in t_meta.get("unique_constraints") or []:
            u_cols = uq["columns"]
            if all(all(uc in rec and rec[uc] is not None for uc in u_cols) for rec in proposed_records):
                unique_sets.append((f"UNIQUE({uq['constraint_name']})", u_cols))

        for label, u_cols in unique_sets:
            for idx, rec in enumerate(proposed_records[:max_rows]):
                where_parts = " AND ".join(f"{c} = %s" for c in u_cols)
                vals = [rec[c] for c in u_cols]
                cur.execute(f"SELECT 1 FROM public.{target_table} WHERE {where_parts} LIMIT 1", vals)
                if cur.fetchone() is not None:
                    msg = f"Row {idx + 1} conflicts with existing {label} {dict(zip(u_cols, vals))}."
                    existing_conflicts.append(msg)
                    blocked_reasons.append(msg)

        for fk in t_meta.get("foreign_keys") or []:
            s_cols = fk["source_columns"]
            p_tbl = fk["target_table"]
            p_cols = fk["target_columns"]
            for idx, rec in enumerate(proposed_records[:max_rows]):
                if all(sc in rec for sc in s_cols):
                    vals = [rec[sc] for sc in s_cols]
                    if any(v is None for v in vals):
                        continue
                    where_parts = " AND ".join(f"{pc} = %s" for pc in p_cols)
                    cur.execute(f"SELECT 1 FROM public.{p_tbl} WHERE {where_parts} LIMIT 1", vals)
                    if cur.fetchone() is None:
                        msg = (
                            f"Row {idx + 1} references missing parent in '{p_tbl}' "
                            f"({dict(zip(p_cols, vals))}) for FK '{fk['constraint_name']}'."
                        )
                        missing_fk_parents.append(msg)
                        blocked_reasons.append(msg)

        snapshot_fp = canonical_sha256(
            {
                "operation": "INSERT",
                "target_table": target_table,
                "affected_count": affected_count,
                "proposed_records": proposed_records[:max_rows],
                "existing_conflicts": existing_conflicts,
                "missing_fk_parents": missing_fk_parents,
            }
        )

        risk_level = _compute_risk_level(
            "INSERT",
            target_table,
            affected_count,
            exceeds_limit,
            blocked_reasons,
            validation.touched_columns,
        )

        return ImpactAnalysisResult(
            operation_type="INSERT",
            target_table=target_table,
            primary_key_columns=pk_cols,
            affected_row_count=affected_count,
            distinct_target_pk_count=affected_count,
            preview_columns=list(proposed_records[0].keys()) if proposed_records else [],
            preview_records=[],  # Keep DB rows separate from proposed INSERT input
            proposed_insert_records=proposed_records,
            existing_db_conflicts=existing_conflicts,
            missing_fk_parents=missing_fk_parents,
            blocked_reasons=blocked_reasons,
            risk_level=risk_level,
            exceeds_row_limit=exceeds_limit,
            max_allowed_rows=max_rows,
            snapshot_fingerprint=snapshot_fp,
            sample_truncated=affected_count > MAX_PREVIEW_ROWS,
            summary=(
                f"INSERT into '{target_table}' proposes {affected_count} row(s). "
                + (f"Blocked: {'; '.join(blocked_reasons)}" if blocked_reasons else "Ready for human review.")
            ),
        )

from __future__ import annotations

from typing import Any, Callable, Optional

from models.approval_schema import ApprovalRecord
from models.operation_schema import DatabaseOperationPlan, OperationExecutionResult
from utils.approval_service import (
    ApprovalService,
    ClaimInvalidatedError,
    IntegrityViolationError,
    compute_receipt_mac,
)
from utils.canonical import canonical_sha256, derive_advisory_lock_keys
from utils.database import get_deleter_connection, get_writer_connection
from utils.impact_analyzer import (
    MAX_PREVIEW_ROWS,
    _check_side_effect_gates,
    get_backend_max_affected_rows,
)
from utils.preview_compiler import PreviewCompiler
from utils.sql_guard import SQLGuard


class RowLimitExceededError(RuntimeError):
    """Raised when affected or projected rows exceed approved_max_rows / MAX_AFFECTED_ROWS."""


class ConcurrencyConflictError(RuntimeError):
    """Raised when live snapshot fingerprint differs from the approved snapshot."""


class AmbiguousMutationError(RuntimeError):
    """Raised when UPDATE ... FROM matches multiple source rows for a single target PK."""


def _recompute_live_snapshot(
    cur: Any,
    plan: DatabaseOperationPlan,
    normalized_sql: str,
    schema_metadata: dict[str, Any],
    max_rows: int,
) -> tuple[str, int]:
    """
    Re-run deterministic AST-compiled bounded count & snapshot queries inside the
    execution transaction before DML, matching ImpactAnalyzer's exact fingerprint formula.
    """
    compiled = PreviewCompiler.compile(
        normalized_sql=normalized_sql,
        parameters=plan.parameters,
        schema_metadata=schema_metadata,
        max_rows=max_rows,
        preview_limit=MAX_PREVIEW_ROWS,
    )
    params = plan.parameters
    target_table = compiled.target_table

    if plan.operation_type in ("UPDATE", "DELETE"):
        if compiled.duplicate_match_sql:
            cur.execute(compiled.duplicate_match_sql, params)
            dup = cur.fetchone()
            if dup is not None:
                raise AmbiguousMutationError(
                    f"Ambiguous UPDATE FROM detected inside transaction: target PK {dup[:-1]} matched {dup[-1]} rows."
                )

        cur.execute(compiled.bounded_count_sql, params)
        bounded_count = int(cur.fetchone()[0])
        if bounded_count > max_rows:
            raise RowLimitExceededError(
                f"Pre-DML bounded count exceeds approved row limit ({max_rows})."
            )

        distinct_targets = bounded_count
        if compiled.distinct_count_sql:
            cur.execute(compiled.distinct_count_sql, params)
            distinct_targets, _raw = cur.fetchone()
            distinct_targets = int(distinct_targets)

        cur.execute(compiled.snapshot_sql, params)
        col_names = [d[0] for d in cur.description]
        rows = cur.fetchmany(max_rows + 1)
        if len(rows) > max_rows and not compiled.source_tables:
            raise RowLimitExceededError(f"Pre-DML snapshot count exceeds approved row limit ({max_rows}).")

        pk_cols = compiled.target_pk_cols
        fp_rows: list[dict[str, Any]] = []
        for r in rows[:max_rows]:
            row_map = dict(zip(col_names, r))
            pk_tuple = tuple(row_map[f"__pk_{pk}"] for pk in pk_cols)
            pk_val = pk_tuple[0] if len(pk_tuple) == 1 else list(pk_tuple)
            before_obj = {k[len("__before_"):]: v for k, v in row_map.items() if k.startswith("__before_")}
            src_obj = {k[len("__src_"):]: v for k, v in row_map.items() if k.startswith("__src_")}
            fp_rows.append({"pk": pk_val, "before": before_obj, "src": src_obj})

        fp = canonical_sha256(
            {
                "operation": plan.operation_type,
                "target_table": target_table,
                "distinct_targets": distinct_targets,
                "rows": fp_rows,
            }
        )
        return fp, distinct_targets

    # INSERT
    t_meta = schema_metadata.get("tables", {}).get(target_table, {})
    pk_cols = compiled.target_pk_cols
    if compiled.projected_count_sql:
        cur.execute(compiled.projected_count_sql, params)
        projected_count = int(cur.fetchone()[0])
        if projected_count > max_rows:
            raise RowLimitExceededError(
                f"Pre-DML projected INSERT SELECT row count exceeds approved limit ({max_rows})."
            )
        cur.execute(compiled.projected_preview_sql, params)
        cols = [d[0] for d in cur.description]
        proposed_records = [dict(zip(cols, r)) for r in cur.fetchmany(MAX_PREVIEW_ROWS)]
        affected_count = projected_count
    else:
        proposed_records = compiled.proposed_insert_records
        affected_count = len(proposed_records)
        if affected_count > max_rows:
            raise RowLimitExceededError(f"INSERT VALUES count ({affected_count}) exceeds limit ({max_rows}).")

    existing_conflicts: list[str] = []
    missing_fk_parents: list[str] = []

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
                existing_conflicts.append(f"Row {idx + 1} conflicts with existing {label} {dict(zip(u_cols, vals))}.")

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
                    missing_fk_parents.append(
                        f"Row {idx + 1} references missing parent in '{p_tbl}' "
                        f"({dict(zip(p_cols, vals))}) for FK '{fk['constraint_name']}'."
                    )

    fp = canonical_sha256(
        {
            "operation": "INSERT",
            "target_table": target_table,
            "affected_count": affected_count,
            "proposed_records": proposed_records[:max_rows],
            "existing_conflicts": existing_conflicts,
            "missing_fk_parents": missing_fk_parents,
        }
    )
    return fp, affected_count


class TransactionExecutor:
    """
    Executes human-approved mutations inside SERIALIZABLE PostgreSQL transactions
    with advisory-lock liveness fencing, post-lock claim re-verification, pre/post-DML
    row limits, HMAC receipts, and idempotent state updates.
    """

    def __init__(
        self,
        approval_service: Optional[ApprovalService] = None,
        writer_conn_factory: Callable[[], Any] = get_writer_connection,
        deleter_conn_factory: Callable[[], Any] = get_deleter_connection,
    ):
        self.approval_service = approval_service or ApprovalService()
        self.writer_conn_factory = writer_conn_factory
        self.deleter_conn_factory = deleter_conn_factory

    def execute_operation(
        self,
        *,
        approval_id: str,
        plan: DatabaseOperationPlan,
        expected_plan_hash: str,
        snapshot_fingerprint: str,
        schema_metadata: dict[str, Any],
        actor_id: str,
        user_request: str = "",
        pre_commit_hook: Optional[Callable[[Any, ApprovalRecord], None]] = None,
    ) -> OperationExecutionResult:
        # 1. Defense-in-depth SQLGuard re-validation
        validation = SQLGuard().validate(
            plan.sql,
            expected_operation=plan.operation_type,
            schema_metadata=schema_metadata,
            parameters=plan.parameters,
        )
        if not validation.is_safe or not validation.normalized_sql:
            raise PermissionError(f"SQLGuard blocked execution: {validation.reason}")

        target_table = validation.target_table or plan.target_table.lower()
        side_effect_blocks = _check_side_effect_gates(
            plan.operation_type, target_table, validation.touched_columns, schema_metadata
        )
        if side_effect_blocks:
            raise PermissionError(f"Execution blocked by side-effect policy: {'; '.join(side_effect_blocks)}")

        # 2. Claim APPROVED -> EXECUTING atomically in governance SQLite store
        claimed = self.approval_service.claim_execution(
            approval_id=approval_id,
            plan=plan,
            normalized_sql=validation.normalized_sql,
            snapshot_fingerprint=snapshot_fingerprint,
            expected_plan_hash=expected_plan_hash,
            executing_actor_id=actor_id,
        )
        assert claimed.idempotency_key is not None
        idempotency_key = claimed.idempotency_key
        lock_hi, lock_lo = derive_advisory_lock_keys(idempotency_key)

        max_rows = min(claimed.approved_max_rows, get_backend_max_affected_rows())

        # 3. Select least-privilege role connection
        if plan.operation_type in ("INSERT", "UPDATE"):
            conn = self.writer_conn_factory()
        elif plan.operation_type == "DELETE":
            conn = self.deleter_conn_factory()
        else:
            raise ValueError(f"Unsupported operation type: {plan.operation_type}")

        commit_attempted = False
        affected = 0
        returned: list[dict[str, Any]] = []
        pg_txid: Optional[int] = None

        try:
            conn.autocommit = False
            with conn.cursor() as cur:
                # 4. SERIALIZABLE transaction + timeouts + safe search_path (no pg_temp)
                cur.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE;")
                cur.execute("SET LOCAL statement_timeout = '10s';")
                cur.execute("SET LOCAL lock_timeout = '3s';")
                cur.execute("SET LOCAL search_path = pg_catalog, public;")

                # 5. Acquire transaction-level advisory lock fence
                cur.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s, %s);", (lock_hi, lock_lo))

                # 6. Post-lock SQLite re-verification (closes advisory-lock race with reconciler)
                self.approval_service.verify_executing_claim(
                    approval_id=approval_id,
                    idempotency_key=idempotency_key,
                    expected_plan_hash=expected_plan_hash,
                )

                # 7. Pre-DML bounded projected/snapshot revalidation inside SERIALIZABLE txn
                live_fp, _live_count = _recompute_live_snapshot(
                    cur, plan, validation.normalized_sql, schema_metadata, max_rows
                )
                if live_fp != claimed.snapshot_fingerprint:
                    raise ConcurrencyConflictError(
                        "Concurrent database modification detected: live snapshot no longer matches approved preview."
                    )

                # 8. Execute parameterized DML
                cur.execute(validation.normalized_sql, plan.parameters)
                affected = int(cur.rowcount or 0)

                # 9. Post-DML row-limit gate before COMMIT
                if affected > max_rows:
                    raise RowLimitExceededError(
                        f"Affected rows ({affected}) exceeded approved maximum ({max_rows}); transaction rolled back."
                    )

                # 10. Collect RETURNING records
                if cur.description:
                    cols = [desc[0] for desc in cur.description]
                    for row in cur.fetchmany(max_rows + 1):
                        returned.append(dict(zip(cols, row)))

                # 11. Record HMAC-authenticated execution receipt inside same PG transaction
                receipt_mac = compute_receipt_mac(
                    idempotency_key=idempotency_key,
                    approval_id=approval_id,
                    operation_id=claimed.operation_id,
                    plan_hash=claimed.plan_hash,
                    operation_type=plan.operation_type,
                    target_table=target_table,
                    execution_outcome="COMMITTED",
                    affected_rows=affected,
                    secret=self.approval_service._receipt_secret,
                )
                cur.execute(
                    "SELECT governance.record_execution_receipt(%s::uuid, %s, %s, %s, %s, %s, %s, %s, %s);",
                    (
                        idempotency_key,
                        approval_id,
                        claimed.operation_id,
                        claimed.plan_hash,
                        plan.operation_type,
                        target_table,
                        "COMMITTED",
                        affected,
                        receipt_mac,
                    ),
                )
                cur.execute("SELECT pg_catalog.pg_current_xact_id()::text::bigint;")
                pg_txid = int(cur.fetchone()[0])

                if pre_commit_hook is not None:
                    pre_commit_hook(conn, claimed)

            # 12. Commit PG transaction; handle ambiguous commit outcomes explicitly
            commit_attempted = True
            conn.commit()

        except Exception as exc:
            pg_sqlstate = getattr(exc, "pgcode", None)
            if commit_attempted:
                # Ambiguous COMMIT outcome: connection/timeout/server error during commit()!
                # NEVER mark FAILED or retry; mark UNKNOWN pending fenced reconciliation.
                self.approval_service.mark_unknown_execution(
                    approval_id=approval_id,
                    idempotency_key=idempotency_key,
                    expected_plan_hash=expected_plan_hash,
                    error_details=f"Ambiguous commit outcome ({pg_sqlstate or type(exc).__name__}): {exc}",
                )
                self.approval_service.audit_logger.log_event(
                    operation_id=claimed.operation_id,
                    approval_id=approval_id,
                    actor_id=actor_id,
                    auth_mode=claimed.auth_mode,
                    user_request=user_request,
                    operation_type=plan.operation_type,
                    target_table=target_table,
                    normalized_sql=validation.normalized_sql,
                    plan_hash=claimed.plan_hash,
                    parameters=plan.parameters,
                    status="UNKNOWN",
                    affected_rows=0,
                    success=False,
                    error_details=str(exc),
                    transaction_outcome="COMMIT_OUTCOME_UNCERTAIN",
                )
                return OperationExecutionResult(
                    success=False,
                    status="UNKNOWN",
                    operation_id=claimed.operation_id,
                    approval_id=approval_id,
                    idempotency_key=idempotency_key,
                    operation_type=plan.operation_type,
                    target_table=target_table,
                    affected_rows=0,
                    message=(
                        "Execution outcome is UNKNOWN due to a connection/commit error. "
                        "Do not retry; run fenced reconciliation to verify PostgreSQL receipt."
                    ),
                    error_code=pg_sqlstate or type(exc).__name__,
                    rolled_back=False,
                )

            # Confirmed pre-commit rollback
            try:
                conn.rollback()
            except Exception:
                pass

            if isinstance(exc, IntegrityViolationError):
                raise

            self.approval_service.fail_execution_idempotent(
                approval_id=approval_id,
                idempotency_key=idempotency_key,
                expected_plan_hash=expected_plan_hash,
                error_details=f"{type(exc).__name__} ({pg_sqlstate}): {exc}",
            )
            self.approval_service.audit_logger.log_event(
                operation_id=claimed.operation_id,
                approval_id=approval_id,
                actor_id=actor_id,
                auth_mode=claimed.auth_mode,
                user_request=user_request,
                operation_type=plan.operation_type,
                target_table=target_table,
                normalized_sql=validation.normalized_sql,
                plan_hash=claimed.plan_hash,
                parameters=plan.parameters,
                status="FAILED",
                affected_rows=0,
                success=False,
                error_details=str(exc),
                transaction_outcome="ROLLED_BACK",
            )
            return OperationExecutionResult(
                success=False,
                status="FAILED",
                operation_id=claimed.operation_id,
                approval_id=approval_id,
                idempotency_key=idempotency_key,
                operation_type=plan.operation_type,
                target_table=target_table,
                affected_rows=0,
                message=f"Mutation rolled back safely: {exc}",
                error_code=pg_sqlstate or type(exc).__name__,
                rolled_back=True,
            )

        finally:
            try:
                conn.close()
            except Exception:
                pass

        # 13. Post-commit idempotent SQLite update (handles race if reconciler settled EXECUTED/UNKNOWN first)
        self.approval_service.complete_execution_idempotent(
            approval_id=approval_id,
            idempotency_key=idempotency_key,
            expected_plan_hash=expected_plan_hash,
            affected_rows=affected,
            pg_txid=pg_txid,
        )
        self.approval_service.audit_logger.log_event(
            operation_id=claimed.operation_id,
            approval_id=approval_id,
            actor_id=actor_id,
            auth_mode=claimed.auth_mode,
            user_request=user_request,
            operation_type=plan.operation_type,
            target_table=target_table,
            normalized_sql=validation.normalized_sql,
            plan_hash=claimed.plan_hash,
            parameters=plan.parameters,
            status="EXECUTED",
            affected_rows=affected,
            success=True,
            transaction_outcome="COMMITTED",
        )
        return OperationExecutionResult(
            success=True,
            status="EXECUTED",
            operation_id=claimed.operation_id,
            approval_id=approval_id,
            idempotency_key=idempotency_key,
            operation_type=plan.operation_type,
            target_table=target_table,
            affected_rows=affected,
            returned_records=returned,
            message=f"{plan.operation_type} on '{target_table}' committed ({affected} row(s) affected).",
            rolled_back=False,
        )

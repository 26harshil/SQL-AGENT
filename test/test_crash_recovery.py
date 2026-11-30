import os
import sqlite3
import sys
from datetime import datetime, timedelta, timezone

import pytest

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from models.operation_schema import DatabaseOperationPlan, ImpactAnalysisResult
from utils.approval_service import ApprovalService, compute_receipt_mac
from utils.canonical import canonical_sha256, derive_advisory_lock_keys
from utils.sql_guard import SQLGuard
from utils.transaction_executor import TransactionExecutor


SCHEMA_META = {
    "tables": {
        "users": {
            "columns": {"user_id": {}, "city": {}},
            "primary_keys": ["user_id"],
            "unique_constraints": [],
            "foreign_keys": [],
            "referenced_by": [],
            "enabled_triggers": [],
            "generated_columns": [],
        }
    }
}


def _setup_approved(tmp_path):
    svc = ApprovalService(
        db_path=tmp_path / "gov.db",
        approval_hmac_secret="app-sec",
        receipt_hmac_secret="rec-sec",
    )
    plan = DatabaseOperationPlan(
        operation_type="UPDATE",
        target_table="users",
        sql="UPDATE users SET city = %(city)s WHERE user_id = %(uid)s RETURNING user_id;",
        parameters={"city": "Rajkot", "uid": 1},
        human_explanation="Update city",
    )
    norm_sql = SQLGuard().validate(plan.sql, expected_operation="UPDATE", schema_metadata=SCHEMA_META, parameters=plan.parameters).normalized_sql
    fp = canonical_sha256(
        {
            "operation": "UPDATE",
            "target_table": "users",
            "distinct_targets": 1,
            "rows": [{"pk": 1, "before": {"user_id": 1, "city": "Halifax"}, "src": {}}],
        }
    )
    impact = ImpactAnalysisResult(
        operation_type="UPDATE",
        target_table="users",
        primary_key_columns=["user_id"],
        affected_row_count=1,
        distinct_target_pk_count=1,
        risk_level="LOW",
        snapshot_fingerprint=fp,
    )
    rec = svc.create_approval_request(
        plan=plan, normalized_sql=norm_sql, impact=impact, operation_id="op-cr", thread_id="th-cr", requested_by="alice"
    )
    rec = svc.approve_request(rec.approval_id, "bob")
    return svc, plan, impact, rec


class FakePgCursor:
    def __init__(self, state):
        self.state = state
        self.description = []
        self._rows = []
        self.rowcount = 0

    def execute(self, sql, params=None):
        self.state["executed_sql"].append(sql)
        if "pg_advisory_xact_lock" in sql:
            # Simulate stalled executor waking up AFTER reconciler marked FAILED
            if self.state.get("on_lock_acquired"):
                self.state["on_lock_acquired"]()
        elif "pg_try_advisory_xact_lock" in sql:
            self._rows = [(self.state.get("try_lock_result", True),)]
        elif "check_execution_receipt" in sql:
            self._rows = [self.state["receipt_row"]] if self.state.get("receipt_row") else []
        elif "AS _bounded_targets" in sql:
            self._rows = [(1,)]
        elif "DISTINCT" in sql:
            self._rows = [(1, 1)]
        elif "__pk_user_id" in sql:
            self.description = [("__pk_user_id",), ("__before_user_id",), ("__before_city",), ("__after_city",)]
            self._rows = [(1, 1, "Halifax", "Rajkot")]
        elif sql.startswith("UPDATE"):
            self.state["dml_ran"] = True
            self.rowcount = 1
            self.description = [("user_id",)]
            self._rows = [(1,)]
        elif "pg_current_xact_id" in sql:
            self._rows = [(1001,)]
        else:
            self._rows = []

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchmany(self, n):
        return self._rows[:n]

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class FakePgConn:
    def __init__(self, state):
        self.state = state
        self.autocommit = True

    def cursor(self):
        return FakePgCursor(self.state)

    def commit(self):
        self.state["pg_committed"] = True
        if self.state.get("fail_on_commit"):
            raise RuntimeError("Simulated socket drop during COMMIT")
        if self.state.get("on_after_commit"):
            self.state["on_after_commit"]()

    def rollback(self):
        self.state["pg_rolled_back"] = True

    def close(self):
        self.state["pg_closed"] = True


def test_post_lock_sqlite_recheck_aborts_if_reconciler_marked_failed(tmp_path):
    svc, plan, impact, rec = _setup_approved(tmp_path)

    state = {"executed_sql": [], "dml_ran": False}

    def _simulate_reconciler_won_first():
        # Retrieve current idempotency_key from SQLite and settle FAILED before executor continues
        row = svc.get_approval(rec.approval_id)
        svc.fail_execution_idempotent(
            approval_id=rec.approval_id,
            idempotency_key=row.idempotency_key,
            expected_plan_hash=rec.plan_hash,
            error_details="Reconciler marked failed while executor stalled.",
        )

    state["on_lock_acquired"] = _simulate_reconciler_won_first

    executor = TransactionExecutor(
        approval_service=svc,
        writer_conn_factory=lambda: FakePgConn(state),
    )
    res = executor.execute_operation(
        approval_id=rec.approval_id,
        plan=plan,
        expected_plan_hash=rec.plan_hash,
        snapshot_fingerprint=impact.snapshot_fingerprint,
        schema_metadata=SCHEMA_META,
        actor_id="bob",
    )
    assert res.success is False
    assert res.status == "FAILED"
    assert state["dml_ran"] is False
    assert state.get("pg_rolled_back") is True


def test_post_commit_executor_reconciler_race_is_idempotent(tmp_path):
    svc, plan, impact, rec = _setup_approved(tmp_path)
    state = {"executed_sql": [], "dml_ran": False}

    def _reconciler_settles_executed_first():
        # Simulates PG releasing advisory lock on commit(), then reconciler running before executor updates SQLite
        cur_rec = svc.get_approval(rec.approval_id)
        svc.complete_execution_idempotent(
            approval_id=rec.approval_id,
            idempotency_key=cur_rec.idempotency_key,
            expected_plan_hash=rec.plan_hash,
            affected_rows=1,
            pg_txid=1001,
        )

    state["on_after_commit"] = _reconciler_settles_executed_first

    executor = TransactionExecutor(
        approval_service=svc,
        writer_conn_factory=lambda: FakePgConn(state),
    )
    res = executor.execute_operation(
        approval_id=rec.approval_id,
        plan=plan,
        expected_plan_hash=rec.plan_hash,
        snapshot_fingerprint=impact.snapshot_fingerprint,
        schema_metadata=SCHEMA_META,
        actor_id="bob",
    )
    assert res.success is True
    assert res.status == "EXECUTED"
    assert svc.get_approval(rec.approval_id).status == "EXECUTED"


def test_ambiguous_commit_sets_unknown_and_periodic_reconciler_resolves_with_lock_held(tmp_path):
    svc, plan, impact, rec = _setup_approved(tmp_path)
    state = {"executed_sql": [], "fail_on_commit": True}

    executor = TransactionExecutor(
        approval_service=svc,
        writer_conn_factory=lambda: FakePgConn(state),
    )
    res = executor.execute_operation(
        approval_id=rec.approval_id,
        plan=plan,
        expected_plan_hash=rec.plan_hash,
        snapshot_fingerprint=impact.snapshot_fingerprint,
        schema_metadata=SCHEMA_META,
        actor_id="bob",
    )
    assert res.status == "UNKNOWN"
    assert res.success is False
    unknown_rec = svc.get_approval(rec.approval_id)
    assert unknown_rec.status == "UNKNOWN"

    # 1. If advisory lock is busy -> reconciler MUST NOT mark FAILED
    busy_state = {"executed_sql": [], "try_lock_result": False}
    busy_out = svc.reconcile_executions(reconciler_conn_factory=lambda: FakePgConn(busy_state))
    assert busy_out[0]["action"] == "DEFERRED_LOCK_BUSY"
    assert svc.get_approval(rec.approval_id).status == "UNKNOWN"

    # 2. If lock acquired and valid receipt present -> UNKNOWN resolves to EXECUTED (non-autocommit held until SQLite commits)
    mac = compute_receipt_mac(
        idempotency_key=unknown_rec.idempotency_key,
        approval_id=unknown_rec.approval_id,
        operation_id=unknown_rec.operation_id,
        plan_hash=unknown_rec.plan_hash,
        operation_type=unknown_rec.operation_type,
        target_table=unknown_rec.target_table,
        execution_outcome="COMMITTED",
        affected_rows=1,
        secret="rec-sec",
    )
    rec_state = {
        "executed_sql": [],
        "try_lock_result": True,
        "receipt_row": (
            unknown_rec.idempotency_key,
            unknown_rec.approval_id,
            unknown_rec.operation_id,
            unknown_rec.plan_hash,
            unknown_rec.operation_type,
            unknown_rec.target_table,
            "COMMITTED",
            1,
            555,
            mac,
            datetime.now(timezone.utc),
        ),
    }
    rec_out = svc.reconcile_executions(reconciler_conn_factory=lambda: FakePgConn(rec_state))
    assert rec_out[0]["action"] == "RECONCILED_EXECUTED"
    assert rec_state.get("pg_committed") is True
    assert svc.get_approval(rec.approval_id).status == "EXECUTED"


def test_reconciler_rejects_tampered_receipt_content(tmp_path):
    svc, plan, impact, rec = _setup_approved(tmp_path)
    claimed = svc.claim_execution(
        approval_id=rec.approval_id,
        plan=plan,
        normalized_sql=rec.normalized_sql,
        snapshot_fingerprint=impact.snapshot_fingerprint,
        expected_plan_hash=rec.plan_hash,
        executing_actor_id="bob",
        lease_seconds=-1,  # immediately expired lease
    )
    bad_mac = compute_receipt_mac(
        idempotency_key=claimed.idempotency_key,
        approval_id=claimed.approval_id,
        operation_id=claimed.operation_id,
        plan_hash="WRONG_HASH",
        operation_type="UPDATE",
        target_table="users",
        execution_outcome="COMMITTED",
        affected_rows=1,
        secret="rec-sec",
    )
    rec_state = {
        "executed_sql": [],
        "try_lock_result": True,
        "receipt_row": (
            claimed.idempotency_key,
            claimed.approval_id,
            claimed.operation_id,
            "WRONG_HASH",
            "UPDATE",
            "users",
            "COMMITTED",
            1,
            777,
            bad_mac,
            datetime.now(timezone.utc),
        ),
    }
    out = svc.reconcile_executions(reconciler_conn_factory=lambda: FakePgConn(rec_state))
    assert out[0]["action"] == "RECEIPT_INVALID_UNKNOWN"
    assert svc.get_approval(rec.approval_id).status == "UNKNOWN"

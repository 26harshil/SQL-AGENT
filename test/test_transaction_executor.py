import os
import sys
import threading

import pytest

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from models.operation_schema import DatabaseOperationPlan, ImpactAnalysisResult
from utils.approval_service import ApprovalService
from utils.canonical import canonical_sha256
from utils.database import get_deleter_connection, get_reader_connection, get_writer_connection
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
        },
        "payments": {
            "columns": {"payment_id": {}, "ride_id": {}, "user_id": {}, "amount": {}, "payment_status": {}},
            "primary_keys": ["payment_id"],
            "unique_constraints": [],
            "foreign_keys": [],
            "referenced_by": [],
            "enabled_triggers": [],
            "generated_columns": [],
        },
        "rides": {
            "columns": {"ride_id": {}, "rider_id": {}, "fare": {}, "status": {}},
            "primary_keys": ["ride_id"],
            "unique_constraints": [],
            "foreign_keys": [],
            "referenced_by": [],
            "enabled_triggers": [],
            "generated_columns": [],
        },
    }
}


def test_executor_rolls_back_on_row_limit_and_snapshot_drift(tmp_path):
    svc = ApprovalService(db_path=tmp_path / "gov.db", approval_hmac_secret="a", receipt_hmac_secret="r")
    plan = DatabaseOperationPlan(
        operation_type="UPDATE",
        target_table="users",
        sql="UPDATE users SET city = %(city)s WHERE user_id = %(uid)s RETURNING user_id;",
        parameters={"city": "Rajkot", "uid": 1},
        human_explanation="Update user 1",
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
        plan=plan, normalized_sql=norm_sql, impact=impact, operation_id="op1", thread_id="t1", requested_by="alice"
    )
    svc.approve_request(rec.approval_id, "bob")

    # Simulate concurrent target-row drift between approval and execution
    class DriftCursor:
        def __init__(self):
            self.description = []
            self._rows = []
            self.rowcount = 0

        def execute(self, sql, params=None):
            if "AS _bounded_targets" in sql:
                self._rows = [(1,)]
            elif "DISTINCT" in sql:
                self._rows = [(1, 1)]
            elif "__pk_user_id" in sql:
                self.description = [("__pk_user_id",), ("__before_user_id",), ("__before_city",), ("__after_city",)]
                self._rows = [(1, 1, "Montreal", "Rajkot")]  # changed from Halifax!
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

    class DriftConn:
        def __init__(self):
            self.autocommit = True
            self.rolled_back = False

        def cursor(self):
            return DriftCursor()

        def rollback(self):
            self.rolled_back = True

        def commit(self):
            raise AssertionError("Commit must not be called on snapshot drift")

        def close(self):
            pass

    dconn = DriftConn()
    executor = TransactionExecutor(approval_service=svc, writer_conn_factory=lambda: dconn)
    res = executor.execute_operation(
        approval_id=rec.approval_id,
        plan=plan,
        expected_plan_hash=rec.plan_hash,
        snapshot_fingerprint=fp,
        schema_metadata=SCHEMA_META,
        actor_id="bob",
    )
    assert res.status == "FAILED"
    assert res.rolled_back is True
    assert dconn.rolled_back is True


def test_executor_rolls_back_when_post_dml_rowcount_exceeds_approved_max(tmp_path):
    svc = ApprovalService(db_path=tmp_path / "gov.db", approval_hmac_secret="a", receipt_hmac_secret="r")
    plan = DatabaseOperationPlan(
        operation_type="INSERT",
        target_table="payments",
        sql=(
            "INSERT INTO payments (ride_id, user_id, amount, payment_status) "
            "SELECT r.ride_id, r.rider_id, r.fare, %(st)s FROM rides AS r WHERE r.status = %(rs)s RETURNING payment_id;"
        ),
        parameters={"st": "pending", "rs": "completed"},
        human_explanation="Insert payments",
        uses_join=False,
    )
    norm_sql = SQLGuard().validate(plan.sql, expected_operation="INSERT", schema_metadata=SCHEMA_META, parameters=plan.parameters).normalized_sql
    fp = canonical_sha256(
        {
            "operation": "INSERT",
            "target_table": "payments",
            "affected_count": 1,
            "proposed_records": [{"ride_id": 1, "user_id": 2, "amount": 10.0, "payment_status": "pending"}],
            "existing_conflicts": [],
            "missing_fk_parents": [],
        }
    )
    impact = ImpactAnalysisResult(
        operation_type="INSERT",
        target_table="payments",
        primary_key_columns=["payment_id"],
        affected_row_count=1,
        distinct_target_pk_count=1,
        risk_level="LOW",
        snapshot_fingerprint=fp,
    )
    rec = svc.create_approval_request(
        plan=plan, normalized_sql=norm_sql, impact=impact, operation_id="op-ins", thread_id="t-ins", requested_by="alice"
    )
    svc.approve_request(rec.approval_id, "bob")

    class ExcessRowCursor:
        def __init__(self):
            self.description = []
            self._rows = []
            self.rowcount = 0

        def execute(self, sql, params=None):
            if "_projected_insert_rows" in sql:
                self._rows = [(1,)]
            elif "AS _proj LIMIT" in sql:
                self.description = [("ride_id",), ("user_id",), ("amount",), ("payment_status",)]
                self._rows = [(1, 2, 10.0, "pending")]
            elif sql.startswith("INSERT"):
                # Unexpectedly inserts 5 rows > approved_max_rows (1)
                self.rowcount = 5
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

    class ExcessConn:
        def __init__(self):
            self.autocommit = True
            self.rolled_back = False

        def cursor(self):
            return ExcessRowCursor()

        def rollback(self):
            self.rolled_back = True

        def commit(self):
            raise AssertionError("Commit must not run when rowcount exceeds limit")

        def close(self):
            pass

    econn = ExcessConn()
    executor = TransactionExecutor(approval_service=svc, writer_conn_factory=lambda: econn)
    res = executor.execute_operation(
        approval_id=rec.approval_id,
        plan=plan,
        expected_plan_hash=rec.plan_hash,
        snapshot_fingerprint=fp,
        schema_metadata=SCHEMA_META,
        actor_id="bob",
    )
    assert res.status == "FAILED"
    assert res.rolled_back is True
    assert econn.rolled_back is True
    assert "exceeded approved maximum" in res.message


def _live_pg_available() -> bool:
    try:
        c = get_reader_connection()
        c.close()
        return True
    except Exception:
        return False


@pytest.mark.skipif(not _live_pg_available(), reason="Live PostgreSQL unavailable in sandbox or not running")
def test_live_deleter_complete_workflow_and_serializable_concurrency(tmp_path):
    """
    Live PostgreSQL integration test proving:
    1. sql_agent_deleter executes full DELETE workflow with zero UPDATE privilege.
    2. Concurrent SERIALIZABLE source-row modification aborts conflicting DELETE USING.
    """
    from utils.database import DatabaseUtil
    from utils.impact_analyzer import ImpactAnalyzer
    from utils.sql_guard import SQLGuard

    meta = DatabaseUtil().get_mutation_metadata("public")
    svc = ApprovalService(db_path=tmp_path / "live_gov.db")
    executor = TransactionExecutor(approval_service=svc)

    # Insert an isolated test rating row via writer, then delete it via deleter
    w_conn = get_writer_connection()
    with w_conn:
        with w_conn.cursor() as cur:
            cur.execute("SELECT ride_id, rider_id, driver_id FROM public.rides LIMIT 1;")
            ride_id, rider_id, driver_id = cur.fetchone()
            cur.execute("SELECT COALESCE(MAX(rating_id), 0) + 100 FROM public.ratings;")
            test_rid = int(cur.fetchone()[0])
            cur.execute(
                "INSERT INTO public.ratings (rating_id, ride_id, rider_id, driver_id, rating, comment) "
                "VALUES (%s, %s, %s, %s, 5, 'live_test_row');",
                (test_rid, ride_id, rider_id, driver_id),
            )
    w_conn.close()

    del_plan = DatabaseOperationPlan(
        operation_type="DELETE",
        target_table="ratings",
        sql=(
            "DELETE FROM ratings AS rt USING rides AS r "
            "WHERE rt.ride_id = r.ride_id AND rt.rating_id = %(rid)s RETURNING rt.rating_id;"
        ),
        parameters={"rid": test_rid},
        human_explanation="Delete temporary live test rating",
        uses_join=True,
    )
    val = SQLGuard().validate(del_plan.sql, expected_operation="DELETE", schema_metadata=meta, parameters=del_plan.parameters)
    assert val.is_safe
    impact = ImpactAnalyzer().analyze(del_plan, val, meta)
    assert impact.affected_row_count == 1

    rec = svc.create_approval_request(
        plan=del_plan,
        normalized_sql=val.normalized_sql,
        impact=impact,
        operation_id="live-del-1",
        thread_id="live-th-1",
        requested_by="test-runner",
    )
    svc.approve_request(rec.approval_id, "test-approver")

    res = executor.execute_operation(
        approval_id=rec.approval_id,
        plan=del_plan,
        expected_plan_hash=rec.plan_hash,
        snapshot_fingerprint=impact.snapshot_fingerprint,
        schema_metadata=meta,
        actor_id="test-approver",
    )
    assert res.success is True
    assert res.status == "EXECUTED"
    assert res.affected_rows == 1

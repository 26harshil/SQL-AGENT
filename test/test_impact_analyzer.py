import os
import sys

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from models.operation_schema import DatabaseOperationPlan
from utils.impact_analyzer import ImpactAnalyzer
from utils.sql_guard import SQLGuard


class FakeCursor:
    def __init__(self, handler):
        self.handler = handler
        self.description = []
        self._rows = []

    def execute(self, sql, params=None):
        self.description, self._rows = self.handler(sql, params)

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchmany(self, n):
        return self._rows[:n]

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class FakeConn:
    def __init__(self, handler):
        self.handler = handler
        self.rolled_back = False

    def cursor(self):
        return FakeCursor(self.handler)

    def rollback(self):
        self.rolled_back = True

    def close(self):
        pass


BASE_META = {
    "tables": {
        "payments": {
            "columns": {"payment_id": {}, "ride_id": {}, "amount": {}, "payment_status": {}},
            "primary_keys": ["payment_id"],
            "unique_constraints": [],
            "foreign_keys": [],
            "referenced_by": [],
            "enabled_triggers": [],
        },
        "rides": {
            "columns": {"ride_id": {}, "rider_id": {}, "fare": {}, "status": {}},
            "primary_keys": ["ride_id"],
            "unique_constraints": [],
            "foreign_keys": [],
            "referenced_by": [],
            "enabled_triggers": [],
        },
        "users": {
            "columns": {"user_id": {}, "email": {}, "first_name": {}, "last_name": {}, "user_type": {}},
            "primary_keys": ["user_id"],
            "unique_constraints": [{"constraint_name": "uq_email", "columns": ["email"]}],
            "foreign_keys": [],
            "referenced_by": [],
            "enabled_triggers": [],
        },
    }
}


def test_update_from_duplicate_match_blocked():
    def handler(sql, params):
        if "SET TRANSACTION" in sql or "SET LOCAL" in sql:
            return [], []
        if "HAVING COUNT(*) > 1" in sql:
            # Target PK 10 matched 2 source rows -> ambiguous!
            return [("payment_id",), ("source_matches",)], [(10, 2)]
        if "AS _bounded_targets" in sql:
            return [("count",)], [(1,)]
        if "DISTINCT" in sql:
            return [("distinct_targets",), ("raw_matches",)], [(1, 2)]
        return [
            ("__pk_payment_id",), ("__before_payment_id",), ("__before_payment_status",),
            ("__after_payment_status",), ("__src_r_ride_id",),
        ], [(10, 10, "pending", "completed", 50)]

    plan = DatabaseOperationPlan(
        operation_type="UPDATE",
        target_table="payments",
        sql=(
            "UPDATE payments AS p SET payment_status = %(st)s FROM rides AS r "
            "WHERE p.ride_id = r.ride_id AND r.status = %(rs)s RETURNING p.payment_id;"
        ),
        parameters={"st": "completed", "rs": "completed"},
        human_explanation="Update payments",
        uses_join=True,
    )
    val = SQLGuard().validate(plan.sql, expected_operation="UPDATE", schema_metadata=BASE_META, parameters=plan.parameters)
    assert val.is_safe

    impact = ImpactAnalyzer(conn_factory=lambda: FakeConn(handler)).analyze(plan, val, BASE_META)
    assert any("Ambiguous UPDATE FROM" in b for b in impact.blocked_reasons)
    assert impact.risk_level == "CRITICAL"


def test_enabled_triggers_and_cascade_fks_hard_blocked():
    trig_meta = {
        "tables": {
            **BASE_META["tables"],
            "payments": {
                **BASE_META["tables"]["payments"],
                "enabled_triggers": [{"trigger_name": "audit_trg", "enabled_mode": "O"}],
                "referenced_by": [
                    {
                        "constraint_name": "fk_child_cascade",
                        "source_table": "refunds",
                        "source_columns": ["payment_id"],
                        "target_table": "payments",
                        "target_columns": ["payment_id"],
                        "delete_rule": "CASCADE",
                        "update_rule": "NO ACTION",
                        "condeferrable": False,
                        "condeferred": False,
                    }
                ],
            },
        }
    }

    def handler(sql, params):
        if "SET " in sql:
            return [], []
        if "AS _bounded_targets" in sql:
            return [("count",)], [(1,)]
        if "DISTINCT" in sql:
            return [("distinct_targets",), ("raw_matches",)], [(1, 1)]
        return [("__pk_payment_id",), ("__before_payment_id",)], [(10, 10)]

    plan = DatabaseOperationPlan(
        operation_type="DELETE",
        target_table="payments",
        sql="DELETE FROM payments WHERE payment_id = %(pid)s RETURNING payment_id;",
        parameters={"pid": 10},
        human_explanation="Delete payment 10",
    )
    val = SQLGuard().validate(plan.sql, expected_operation="DELETE", schema_metadata=trig_meta, parameters=plan.parameters)
    impact = ImpactAnalyzer(conn_factory=lambda: FakeConn(handler)).analyze(plan, val, trig_meta)
    assert any("enabled user-defined triggers" in b for b in impact.blocked_reasons)
    assert any("ON DELETE CASCADE" in b for b in impact.blocked_reasons)


def test_insert_separates_proposed_from_db_and_counts_projected_insert_select(monkeypatch):
    monkeypatch.setenv("MAX_AFFECTED_ROWS", "5")

    def handler(sql, params):
        if "SET " in sql:
            return [], []
        if "_projected_insert_rows" in sql:
            # Fan-out projected 6 rows > MAX_AFFECTED_ROWS (5)
            return [("count",)], [(6,)]
        if "AS _proj LIMIT" in sql:
            return [("ride_id",), ("amount",), ("payment_status",)], [(1, 20.0, "pending")] * 5
        return [], []

    plan = DatabaseOperationPlan(
        operation_type="INSERT",
        target_table="payments",
        sql=(
            "INSERT INTO payments (ride_id, amount, payment_status) "
            "SELECT r.ride_id, r.fare, %(st)s FROM rides AS r JOIN users AS u ON u.user_id = r.rider_id "
            "WHERE r.status = %(rs)s RETURNING payment_id;"
        ),
        parameters={"st": "pending", "rs": "completed"},
        human_explanation="Insert payments from completed rides",
        uses_join=True,
    )
    val = SQLGuard().validate(plan.sql, expected_operation="INSERT", schema_metadata=BASE_META, parameters=plan.parameters)
    assert val.is_safe

    impact = ImpactAnalyzer(conn_factory=lambda: FakeConn(handler)).analyze(plan, val, BASE_META)
    assert impact.exceeds_row_limit is True
    assert impact.preview_records == []  # Never conflates proposed INSERT input with DB rows
    assert len(impact.proposed_insert_records) == 5
    assert any("MAX_AFFECTED_ROWS" in b for b in impact.blocked_reasons)

import os
import sys

from langchain_core.messages import HumanMessage
from langgraph.types import Command

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from agents.database_operations import build_database_operations_graph, get_sqlite_checkpointer
from models.operation_schema import DatabaseOperationPlan, MutationPlannerOutput
from models.schema import RouterSchema
from utils.approval_service import ApprovalService
from utils.impact_analyzer import ImpactAnalyzer
from utils.transaction_executor import TransactionExecutor


FAKE_META = {
    "tables": {
        "users": {
            "columns": {
                "user_id": {"data_type": "integer", "is_nullable": False},
                "first_name": {"data_type": "character varying", "is_nullable": False},
                "last_name": {"data_type": "character varying", "is_nullable": False},
                "email": {"data_type": "character varying", "is_nullable": False},
                "city": {"data_type": "character varying", "is_nullable": True},
                "user_type": {"data_type": "character varying", "is_nullable": False},
            },
            "not_null_no_default": ["user_id", "first_name", "last_name", "email", "user_type"],
            "primary_keys": ["user_id"],
            "unique_constraints": [],
            "foreign_keys": [],
            "referenced_by": [],
            "enabled_triggers": [],
            "generated_columns": [],
        }
    },
    "pg_proc_builtins": {},
    "prompt_context": "Table: users",
}


class FakeDBUtil:
    def get_mutation_metadata(self, schema_name="public"):
        return FAKE_META


class FakeStructuredLLM:
    def __init__(self, output):
        self.output = output

    def invoke(self, prompt):
        return self.output


class FakeLLM:
    def __init__(self, output):
        self.output = output

    def with_structured_output(self, schema):
        return FakeStructuredLLM(self.output)


class FakeExecCursor:
    def __init__(self, mode="impact"):
        self.mode = mode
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
            self._rows = [(1, 1, "Halifax", "Rajkot")]
        elif sql.startswith("UPDATE"):
            self.rowcount = 1
            self.description = [("user_id",), ("city",)]
            self._rows = [(1, "Rajkot")]
        elif "pg_current_xact_id" in sql:
            self._rows = [(42,)]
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


class FakeExecConn:
    def __init__(self):
        self.autocommit = True

    def cursor(self):
        return FakeExecCursor()

    def commit(self):
        pass

    def rollback(self):
        pass

    def close(self):
        pass


def test_router_schema_supports_all_routes():
    for r in ("sql", "database_write", "etl", "clarify"):
        obj = RouterSchema(answer=r, comments="ok")
        assert obj.answer == r


def test_clarification_triggered_when_not_null_columns_missing(tmp_path):
    clarify_out = MutationPlannerOutput(
        needs_clarification=True,
        clarification_question="Please provide last_name, user_type, and user_id to add Rahul.",
        missing_required_columns=["user_id", "last_name", "user_type"],
        plan=None,
    )
    svc = ApprovalService(db_path=tmp_path / "gov.db", approval_hmac_secret="a", receipt_hmac_secret="r")
    graph = build_database_operations_graph(
        checkpointer=get_sqlite_checkpointer(tmp_path / "ckpt.db"),
        approval_service=svc,
        impact_analyzer=ImpactAnalyzer(conn_factory=lambda: FakeExecConn()),
        executor=TransactionExecutor(approval_service=svc, writer_conn_factory=lambda: FakeExecConn()),
        db_util=FakeDBUtil(),
        llm=FakeLLM(clarify_out),
    )
    res = graph.invoke(
        {"user_question": "Add a new user named Rahul with email rahul@example.com.", "thread_id": "t-clar"},
        config={"configurable": {"thread_id": "t-clar"}},
    )
    assert res["needs_clarification"] is True
    assert "last_name" in res["clarification_question"]


def test_hitl_interrupt_and_resume_across_sqlite_checkpoint_restart(tmp_path):
    plan = DatabaseOperationPlan(
        operation_type="UPDATE",
        target_table="users",
        sql="UPDATE users SET city = %(city)s WHERE user_id = %(uid)s RETURNING user_id, city;",
        parameters={"city": "Rajkot", "uid": 1},
        human_explanation="Update user 1 city to Rajkot",
    )
    planner_out = MutationPlannerOutput(needs_clarification=False, plan=plan)

    gov_db = tmp_path / "gov.db"
    ckpt_db = tmp_path / "ckpt.db"

    svc1 = ApprovalService(db_path=gov_db, approval_hmac_secret="a", receipt_hmac_secret="r")
    g1 = build_database_operations_graph(
        checkpointer=get_sqlite_checkpointer(ckpt_db),
        approval_service=svc1,
        impact_analyzer=ImpactAnalyzer(conn_factory=lambda: FakeExecConn()),
        executor=TransactionExecutor(approval_service=svc1, writer_conn_factory=lambda: FakeExecConn()),
        db_util=FakeDBUtil(),
        llm=FakeLLM(planner_out),
    )
    paused = g1.invoke(
        {"user_question": "Change city to Rajkot for user 1", "thread_id": "restart-th", "requested_by": "alice"},
        config={"configurable": {"thread_id": "restart-th"}},
    )
    assert "__interrupt__" in paused
    approval_id = paused["__interrupt__"][0].value["approval_id"]

    # Simulate process restart: brand new ApprovalService & compiled graph over same SQLite files
    svc2 = ApprovalService(db_path=gov_db, approval_hmac_secret="a", receipt_hmac_secret="r")
    svc2.approve_request(approval_id, "bob")

    g2 = build_database_operations_graph(
        checkpointer=get_sqlite_checkpointer(ckpt_db),
        approval_service=svc2,
        impact_analyzer=ImpactAnalyzer(conn_factory=lambda: FakeExecConn()),
        executor=TransactionExecutor(approval_service=svc2, writer_conn_factory=lambda: FakeExecConn()),
        db_util=FakeDBUtil(),
        llm=FakeLLM(planner_out),
    )
    resumed = g2.invoke(
        Command(resume={"approval_id": approval_id, "decision": "APPROVE", "actor_id": "bob"}),
        config={"configurable": {"thread_id": "restart-th"}},
    )
    assert resumed["execution_result"].status == "EXECUTED"
    assert resumed["execution_result"].affected_rows == 1


def test_regression_existing_sql_and_etl_graphs_compile_and_guard():
    # Ensure existing graphs import cleanly and SQLAnalyst guard still enforces read-only
    from agents.data_agent import data_agent
    from agents.etl_analyst import etl_analyst
    from agents.sql_analyst import deterministic_sql_guard, sql_analyst
    from models.schema import AgentSchema

    assert sql_analyst is not None
    assert etl_analyst is not None
    assert data_agent is not None

    bad_state = AgentSchema(generated_sql_query="DELETE FROM users WHERE user_id = 1;")
    guard_out = deterministic_sql_guard(bad_state)
    assert guard_out["sql_guard_passed"] is False
    assert guard_out["is_safe"] == "No"

    good_state = AgentSchema(generated_sql_query="SELECT user_id, city FROM users LIMIT 5;")
    guard_ok = deterministic_sql_guard(good_state)
    assert guard_ok["sql_guard_passed"] is True


def test_delete_draft_fast_path_supports_all_user_fields_without_llm(tmp_path):
    from unittest.mock import patch
    from backend.dependencies.auth import ActorContext
    from backend.schemas.db_ops import OperationDraftRequest, OperationStageRequest
    from backend.services.operation_draft_service import OperationDraftService

    meta_with_ord = {
        "tables": {
            "users": {
                "columns": {
                    "user_id": {"data_type": "integer", "udt_name": "int4", "is_nullable": False, "column_default": None, "is_generated": False, "ordinal_position": 1},
                    "first_name": {"data_type": "character varying", "udt_name": "varchar", "is_nullable": False, "column_default": None, "is_generated": False, "ordinal_position": 2},
                    "last_name": {"data_type": "character varying", "udt_name": "varchar", "is_nullable": False, "column_default": None, "is_generated": False, "ordinal_position": 3},
                    "email": {"data_type": "character varying", "udt_name": "varchar", "is_nullable": False, "column_default": None, "is_generated": False, "ordinal_position": 4},
                },
                "not_null_no_default": ["user_id", "first_name", "last_name", "email"],
                "primary_keys": ["user_id"],
                "unique_constraints": [{"constraint_name": "users_email_key", "columns": ["email"]}],
                "foreign_keys": [],
                "referenced_by": [],
                "enabled_triggers": [],
                "generated_columns": [],
            }
        },
        "pg_proc_builtins": {},
        "prompt_context": "Table: users",
    }

    class FakeLookupCursor:
        def __init__(self):
            self.description = [("user_id",), ("first_name",), ("last_name",), ("email",)]
            self.last_sql = ""
            self.last_params = {}

        def execute(self, sql, params=None):
            if "SELECT *" in sql:
                self.last_sql = sql
                self.last_params = params or {}

        def fetchall(self):
            return [(10, "Harshil", "Solanki", "harshil@example.com")]

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class FakeLookupConn:
        def __init__(self):
            self.cursor_obj = FakeLookupCursor()

        def cursor(self):
            return self.cursor_obj

        def rollback(self):
            pass

        def close(self):
            pass

    class FakeLookupDB:
        def get_mutation_metadata(self, schema_name="public"):
            return meta_with_ord

        def get_connection(self):
            return FakeLookupConn()

        @staticmethod
        def _json_safe(v):
            return v

    svc = OperationDraftService(db_path=tmp_path / "gov.db", db_util=FakeLookupDB())
    actor = ActorContext(actor_id="alice", roles=["db_writer"], auth_mode="demo")

    # Fail if pick_llm is ever called for any of these requests
    with patch("backend.services.operation_draft_service.pick_llm", side_effect=AssertionError("LLM should not be called")):
        # 1. Explicit column filters (first_name, last_name, email, user_id)
        for filt, expected_val in [
            ({"first_name": "Harshil"}, "Harshil"),
            ({"last_name": "Solanki"}, "Solanki"),
            ({"email": "harshil@example.com"}, "harshil@example.com"),
            ({"user_id": "10"}, 10),
        ]:
            resp = svc.create_draft(
                OperationDraftRequest(operation_type="DELETE", table_name="users", filters=filt),
                actor=actor,
            )
            assert not resp.needs_clarification
            assert resp.target_table == "users"
            assert len(resp.existing_records) == 1
            draft_row = svc._get_draft(resp.draft_id)
            assert draft_row["where_params"]["w_0"] == expected_val

        # 2. Natural-language fast-path prompts (including "name Harshil Solanki")
        for nl_prompt in [
            "Delete the user whose email is harshil@example.com",
            "Delete user with user_id 10",
            "Delete user with last_name Solanki",
            "Delete user with name Harshil Solanki",
        ]:
            resp = svc.create_draft(
                OperationDraftRequest(operation_type="DELETE", prompt=nl_prompt),
                actor=actor,
            )
            assert not resp.needs_clarification, resp.clarification_question
            assert resp.target_table == "users"
            assert len(resp.existing_records) == 1

        # 3. Staging with selected_pks produces exact PK DELETE
        plan = svc._compile_plan(
            svc._get_draft(resp.draft_id),
            OperationStageRequest(draft_id=resp.draft_id, selected_pks=[{"user_id": 10}]),
            meta_with_ord,
        )
        assert plan.sql == "DELETE FROM users WHERE user_id = %(w_pk_0)s RETURNING user_id"
        assert plan.parameters == {"w_pk_0": 10}

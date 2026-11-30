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

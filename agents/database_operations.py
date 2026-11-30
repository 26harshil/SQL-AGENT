from __future__ import annotations

import os
import sqlite3
import sys
import uuid
from pathlib import Path
from typing import Any, Optional

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from langchain_core.messages import AIMessage
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from models.operation_schema import (
    DatabaseOperationState,
    MutationPlannerOutput,
    OperationExecutionResult,
)
from utils.approval_service import ApprovalService
from utils.audit_logger import AuditLogger
from utils.database import DatabaseUtil
from utils.impact_analyzer import ImpactAnalyzer
from utils.llm_picks import pick_llm
from utils.sql_guard import SQLGuard
from utils.transaction_executor import TransactionExecutor


def get_sqlite_checkpointer(db_path: str | Path = "data/langgraph_checkpoints.db") -> SqliteSaver:
    """Create a persistent SQLite LangGraph checkpointer surviving process restarts."""
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False)
    conn.execute("PRAGMA journal_mode=WAL;")
    saver = SqliteSaver(conn)
    saver.setup()
    return saver


def build_database_operations_graph(
    *,
    checkpointer: Any = None,
    approval_service: Optional[ApprovalService] = None,
    impact_analyzer: Optional[ImpactAnalyzer] = None,
    executor: Optional[TransactionExecutor] = None,
    db_util: Optional[DatabaseUtil] = None,
    llm: Any = None,
):
    """Build and compile the HITL Database Operations LangGraph workflow."""
    _approval_svc = approval_service or ApprovalService()
    _audit_logger = _approval_svc.audit_logger
    _impact = impact_analyzer or ImpactAnalyzer()
    _executor = executor or TransactionExecutor(approval_service=_approval_svc)
    _db_util = db_util or DatabaseUtil()
    _sql_guard = SQLGuard()
    _checkpointer = checkpointer or get_sqlite_checkpointer()

    def introspect_schema_node(state: DatabaseOperationState) -> dict[str, Any]:
        op_id = state.operation_id or str(uuid.uuid4())
        t_id = state.thread_id or str(uuid.uuid4())
        if state.schema_metadata and state.schema_metadata.get("tables"):
            return {
                "operation_id": op_id,
                "thread_id": t_id,
                "schema_metadata": state.schema_metadata,
                "schema_context": state.schema_context or state.schema_metadata.get("prompt_context", ""),
            }
        metadata = _db_util.get_mutation_metadata("public")
        return {
            "operation_id": op_id,
            "thread_id": t_id,
            "schema_metadata": metadata,
            "schema_context": metadata.get("prompt_context", ""),
        }

    def plan_operation_node(state: DatabaseOperationState) -> dict[str, Any]:
        if state.plan is not None:
            return {"needs_clarification": False, "plan": state.plan}

        model = llm or pick_llm("medium")
        structured_llm = model.with_structured_output(MutationPlannerOutput)

        prompt = f"""
You are a senior PostgreSQL database operations planner.
Generate ONLY a single safe, parameterized INSERT, UPDATE, or DELETE plan, OR ask for clarification.

DATABASE SCHEMA & CONSTRAINTS:
{state.schema_context}

STRICT RULES:
1. Generate PostgreSQL-compatible SQL only (one single statement).
2. Always use named psycopg2 parameter placeholders %(param_name)s and supply exact values in `parameters`.
3. Every mutation MUST include a `RETURNING` clause (e.g. `RETURNING <pk_col>`).
4. UPDATE and DELETE MUST include a meaningful conjunctive (AND) WHERE clause referencing the target table; never use OR or constant predicates.
5. For JOIN-based mutations use PostgreSQL syntax:
   - `UPDATE target AS t SET ... FROM src AS s WHERE t.key = s.key AND ... RETURNING ...`
   - `DELETE FROM target AS t USING src AS s WHERE t.key = s.key AND ... RETURNING ...`
   - `INSERT INTO target (cols...) SELECT ... FROM ... JOIN ... WHERE ... RETURNING ...`
   Never use LEFT/RIGHT/FULL/CROSS JOIN in mutations; use INNER JOIN only.
6. Never modify primary keys, generated columns, or use ON CONFLICT / CTEs / volatile functions (random(), now(), nextval()).
7. AMBIGUITY & MISSING REQUIRED FIELDS:
   - If the request is an INSERT that omits required NOT NULL columns without defaults (e.g. `last_name`, `user_type`, `email`, or `user_id` if no default exists), set `needs_clarification=True`, list `missing_required_columns`, and ask a clear `clarification_question`. Do NOT invent placeholder values!
   - If table/column intent is genuinely ambiguous, set `needs_clarification=True` and ask a concise `clarification_question`.
8. Never guess table or column names. Do not execute anything.

USER REQUEST:
{state.user_question}
""".strip()

        planner_out: MutationPlannerOutput = structured_llm.invoke(prompt)
        if planner_out.needs_clarification or planner_out.plan is None:
            q = planner_out.clarification_question or (
                "Please clarify the required details before I generate a database mutation."
            )
            _audit_logger.log_event(
                operation_id=state.operation_id,
                actor_id=state.requested_by,
                auth_mode=state.auth_mode,
                user_request=state.user_question,
                status="CLARIFICATION_REQUIRED",
                success=False,
                error_details=q,
                transaction_outcome="CLARIFICATION_REQUESTED",
            )
            return {
                "needs_clarification": True,
                "clarification_question": q,
                "final_answer": q,
                "messages": [AIMessage(content=q)],
            }

        return {
            "needs_clarification": False,
            "plan": planner_out.plan,
        }

    def validate_sql_node(state: DatabaseOperationState) -> dict[str, Any]:
        plan = state.plan
        if plan is None:
            return {"error": "No operation plan was generated."}

        validation = _sql_guard.validate(
            plan.sql,
            expected_operation=plan.operation_type,
            schema_metadata=state.schema_metadata,
            parameters=plan.parameters,
        )
        if not validation.is_safe:
            _audit_logger.log_event(
                operation_id=state.operation_id,
                actor_id=state.requested_by,
                auth_mode=state.auth_mode,
                user_request=state.user_question,
                operation_type=plan.operation_type,
                target_table=plan.target_table,
                normalized_sql=plan.sql,
                parameters=plan.parameters,
                status="GUARD_REJECTED",
                success=False,
                error_details=validation.reason,
                transaction_outcome="BLOCKED_BY_SQLGUARD",
            )
            msg = f"Mutation rejected by SQLGuard: {validation.reason}"
            return {
                "validation_result": validation,
                "error": msg,
                "final_answer": msg,
                "messages": [AIMessage(content=msg)],
            }

        if validation.target_table != plan.target_table.lower():
            msg = f"Target table mismatch: plan='{plan.target_table}', AST='{validation.target_table}'."
            return {
                "validation_result": validation,
                "error": msg,
                "final_answer": msg,
                "messages": [AIMessage(content=msg)],
            }

        return {"validation_result": validation}

    def analyze_impact_node(state: DatabaseOperationState) -> dict[str, Any]:
        assert state.plan is not None and state.validation_result is not None
        impact = _impact.analyze(state.plan, state.validation_result, state.schema_metadata)

        if impact.blocked_reasons or impact.exceeds_row_limit:
            reason_str = "; ".join(impact.blocked_reasons) or "Policy limit exceeded."
            _audit_logger.log_event(
                operation_id=state.operation_id,
                actor_id=state.requested_by,
                auth_mode=state.auth_mode,
                user_request=state.user_question,
                operation_type=state.plan.operation_type,
                target_table=impact.target_table,
                normalized_sql=state.validation_result.normalized_sql or state.plan.sql,
                parameters=state.plan.parameters,
                status="POLICY_BLOCKED",
                affected_rows=impact.affected_row_count,
                success=False,
                error_details=reason_str,
                transaction_outcome="BLOCKED_BY_IMPACT_POLICY",
            )
            msg = f"Mutation blocked before approval: {reason_str}"
            return {
                "impact_analysis": impact,
                "error": msg,
                "final_answer": msg,
                "messages": [AIMessage(content=msg)],
            }

        return {"impact_analysis": impact}

    def create_approval_node(state: DatabaseOperationState) -> dict[str, Any]:
        assert state.plan is not None
        assert state.validation_result is not None and state.validation_result.normalized_sql is not None
        assert state.impact_analysis is not None

        record = _approval_svc.create_approval_request(
            plan=state.plan,
            normalized_sql=state.validation_result.normalized_sql,
            impact=state.impact_analysis,
            operation_id=state.operation_id,
            thread_id=state.thread_id,
            requested_by=state.requested_by,
            auth_mode=state.auth_mode,
        )

        _audit_logger.log_event(
            operation_id=state.operation_id,
            approval_id=record.approval_id,
            actor_id=state.requested_by,
            auth_mode=state.auth_mode,
            user_request=state.user_question,
            operation_type=state.plan.operation_type,
            target_table=record.target_table,
            normalized_sql=record.normalized_sql,
            plan_hash=record.plan_hash,
            parameters=state.plan.parameters,
            status="PENDING_APPROVAL",
            affected_rows=state.impact_analysis.affected_row_count,
            success=False,
            transaction_outcome="AWAITING_HUMAN_APPROVAL",
        )
        return {
            "approval_id": record.approval_id,
            "plan_hash": record.plan_hash,
        }

    def human_approval_node(state: DatabaseOperationState) -> dict[str, Any]:
        """Pure interrupt node (idempotent on LangGraph replay/resume)."""
        assert state.plan is not None
        assert state.impact_analysis is not None
        assert state.approval_id is not None

        record = _approval_svc.get_approval(state.approval_id)
        resume_payload = interrupt(
            {
                "approval_id": record.approval_id,
                "operation_id": state.operation_id,
                "plan_hash": record.plan_hash,
                "operation_type": record.operation_type,
                "target_table": record.target_table,
                "normalized_sql": record.normalized_sql,
                "parameters": state.plan.parameters,
                "human_explanation": state.plan.human_explanation,
                "risk_level": record.risk_level,
                "affected_row_count": state.impact_analysis.affected_row_count,
                "approved_max_rows": record.approved_max_rows,
                "expires_at": record.expires_at.isoformat(),
                "impact_summary": state.impact_analysis.summary,
                "before_after_diff": state.impact_analysis.before_after_diff,
                "preview_records": state.impact_analysis.preview_records,
                "proposed_insert_records": state.impact_analysis.proposed_insert_records,
                "foreign_key_warnings": state.impact_analysis.foreign_key_warnings,
            }
        )

        return {
            "approval_decision": resume_payload if isinstance(resume_payload, dict) else {},
        }

    def verify_and_execute_node(state: DatabaseOperationState) -> dict[str, Any]:
        assert state.plan is not None and state.impact_analysis is not None
        decision_dict = state.approval_decision or {}
        approval_id = state.approval_id or decision_dict.get("approval_id", "")
        actor_id = decision_dict.get("actor_id") or state.requested_by

        if not approval_id:
            res = OperationExecutionResult(
                success=False,
                status="REJECTED",
                operation_id=state.operation_id,
                operation_type=state.plan.operation_type,
                target_table=state.plan.target_table,
                message="Missing backend approval_id.",
            )
            return {"execution_result": res, "final_answer": res.message, "messages": [AIMessage(content=res.message)]}

        # Always verify authoritative backend ApprovalRecord (never trust frontend approved=True)
        record = _approval_svc.get_approval(approval_id)
        if record.status == "REJECTED" or decision_dict.get("decision") == "REJECT":
            _audit_logger.log_event(
                operation_id=state.operation_id,
                approval_id=approval_id,
                actor_id=actor_id,
                auth_mode=record.auth_mode,
                user_request=state.user_question,
                operation_type=record.operation_type,
                target_table=record.target_table,
                normalized_sql=record.normalized_sql,
                plan_hash=record.plan_hash,
                parameters=state.plan.parameters,
                status="REJECTED",
                affected_rows=0,
                success=False,
                error_details=record.rejection_reason or "Rejected by human operator.",
                transaction_outcome="CANCELLED_BY_HUMAN",
            )
            res = OperationExecutionResult(
                success=False,
                status="REJECTED",
                operation_id=state.operation_id,
                approval_id=approval_id,
                operation_type=record.operation_type,
                target_table=record.target_table,
                message=f"Operation rejected ({record.rejection_reason or 'cancelled by operator'}).",
            )
            return {"execution_result": res, "final_answer": res.message, "messages": [AIMessage(content=res.message)]}

        res = _executor.execute_operation(
            approval_id=approval_id,
            plan=state.plan,
            expected_plan_hash=state.plan_hash or record.plan_hash,
            snapshot_fingerprint=state.impact_analysis.snapshot_fingerprint,
            schema_metadata=state.schema_metadata,
            actor_id=actor_id,
            user_request=state.user_question,
        )
        return {
            "execution_result": res,
            "final_answer": res.message,
            "messages": [AIMessage(content=res.message)],
        }

    def route_after_plan(state: DatabaseOperationState) -> str:
        return "end" if state.needs_clarification or state.plan is None else "validate_sql"

    def route_after_validation(state: DatabaseOperationState) -> str:
        return "end" if state.error else "analyze_impact"

    def route_after_impact(state: DatabaseOperationState) -> str:
        return "end" if state.error else "create_approval"

    graph = StateGraph(DatabaseOperationState)
    graph.add_node("introspect_schema", introspect_schema_node)
    graph.add_node("plan_operation", plan_operation_node)
    graph.add_node("validate_sql", validate_sql_node)
    graph.add_node("analyze_impact", analyze_impact_node)
    graph.add_node("create_approval", create_approval_node)
    graph.add_node("human_approval", human_approval_node)
    graph.add_node("verify_and_execute", verify_and_execute_node)

    graph.add_edge(START, "introspect_schema")
    graph.add_edge("introspect_schema", "plan_operation")
    graph.add_conditional_edges("plan_operation", route_after_plan, {"validate_sql": "validate_sql", "end": END})
    graph.add_conditional_edges("validate_sql", route_after_validation, {"analyze_impact": "analyze_impact", "end": END})
    graph.add_conditional_edges("analyze_impact", route_after_impact, {"create_approval": "create_approval", "end": END})
    graph.add_edge("create_approval", "human_approval")
    graph.add_edge("human_approval", "verify_and_execute")
    graph.add_edge("verify_and_execute", END)

    return graph.compile(checkpointer=_checkpointer)


# Lazy/default compiled graph instance for application use
database_operations_agent = build_database_operations_graph()

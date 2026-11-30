from __future__ import annotations

import time
import uuid
from typing import Any, Iterator

from agents.sql_analyst import sql_analyst
from backend.schemas.sql_ops import ChartHint, SQLQueryRequest, SQLQueryResponse
from backend.services.history_service import ExecutionHistoryService
from utils.database import DatabaseUtil


def _infer_chart_hint(columns: list[str], rows: list[dict[str, Any]]) -> ChartHint:
    if not columns or not rows or len(rows) < 2 or len(rows) > 50:
        return ChartHint(recommended=False, chart_type="none")

    numeric_cols: list[str] = []
    categorical_cols: list[str] = []
    for col in columns:
        sample_vals = [r.get(col) for r in rows if r.get(col) is not None]
        if not sample_vals:
            continue
        if all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in sample_vals):
            numeric_cols.append(col)
        elif all(isinstance(v, str) for v in sample_vals):
            categorical_cols.append(col)

    if not numeric_cols or not categorical_cols:
        return ChartHint(recommended=False, chart_type="none")

    x_col = categorical_cols[0]
    chart_type = "pie" if (len(rows) <= 6 and len(numeric_cols) == 1) else "bar"
    if any(tok in x_col.lower() for tok in ("date", "day", "month", "year", "time")):
        chart_type = "line"

    return ChartHint(
        recommended=True,
        chart_type=chart_type,
        x_key=x_col,
        y_keys=numeric_cols[:3],
    )


class SQLAnalyticsService:
    """Executes natural-language SELECT queries via sql_analyst LangGraph with structured output."""

    def __init__(
        self,
        db_util: DatabaseUtil | None = None,
        history_service: ExecutionHistoryService | None = None,
    ):
        self.db_util = db_util or DatabaseUtil()
        self.history = history_service or ExecutionHistoryService()

    def _build_response(
        self,
        *,
        execution_id: str,
        req: SQLQueryRequest,
        state: dict[str, Any],
        elapsed_ms: float,
        actor_id: str,
    ) -> SQLQueryResponse:
        guard_passed = bool(state.get("sql_guard_passed", False))
        llm_safe = state.get("is_safe", "No")
        norm_sql = state.get("normalized_sql") or state.get("generated_sql_query", "")

        if not guard_passed or llm_safe != "Yes":
            reason = state.get("comments") or state.get("sql_guard_reason") or "Query rejected by safety guardrails."
            self.history.record(
                execution_id=execution_id,
                category="SQL",
                operation_type="SELECT",
                actor_id=actor_id,
                user_request=req.question,
                status="REJECTED",
                duration_ms=elapsed_ms,
                summary=reason,
                metadata={"generated_sql": state.get("generated_sql_query", "")},
            )
            return SQLQueryResponse(
                execution_id=execution_id,
                question=req.question,
                curated_question=state.get("curated_ques", ""),
                generated_sql=state.get("generated_sql_query", ""),
                normalized_sql=state.get("normalized_sql"),
                sql_guard_passed=guard_passed,
                sql_guard_reason=state.get("sql_guard_reason", ""),
                llm_is_safe=llm_safe,
                llm_comments=state.get("comments", ""),
                execution_status="REJECTED",
                execution_time_ms=elapsed_ms,
                explanation=state.get("final_answer", reason),
                error=reason,
            )

        # Fetch structured rows using the validated read-only SQL
        structured = self.db_util.execute_sql_structured(norm_sql, max_rows=1000)
        all_rows = structured["rows"]
        total_rows = structured["row_count"]
        start_idx = (req.page - 1) * req.page_size
        paged_rows = all_rows[start_idx : start_idx + req.page_size]
        chart_hint = _infer_chart_hint(structured["columns"], all_rows)

        self.history.record(
            execution_id=execution_id,
            category="SQL",
            operation_type="SELECT",
            actor_id=actor_id,
            user_request=req.question,
            status="SUCCESS",
            duration_ms=elapsed_ms,
            affected_rows=total_rows,
            summary=f"Returned {total_rows} row(s)",
            metadata={"normalized_sql": norm_sql},
        )

        return SQLQueryResponse(
            execution_id=execution_id,
            question=req.question,
            curated_question=state.get("curated_ques", ""),
            generated_sql=state.get("generated_sql_query", ""),
            normalized_sql=norm_sql,
            sql_guard_passed=True,
            sql_guard_reason=state.get("sql_guard_reason", ""),
            llm_is_safe="Yes",
            llm_comments=state.get("comments", ""),
            execution_status="SUCCESS",
            columns=structured["columns"],
            rows=paged_rows,
            row_count=len(paged_rows),
            total_rows=total_rows,
            truncated=structured["truncated"],
            execution_time_ms=structured["execution_time_ms"],
            explanation=state.get("final_answer", ""),
            chart_hint=chart_hint,
        )

    def run_query(self, req: SQLQueryRequest, *, actor_id: str) -> SQLQueryResponse:
        execution_id = str(uuid.uuid4())
        start = time.perf_counter()
        result_state = sql_analyst.invoke({"user_question": req.question})
        elapsed_ms = round((time.perf_counter() - start) * 1000, 2)
        return self._build_response(
            execution_id=execution_id,
            req=req,
            state=result_state,
            elapsed_ms=elapsed_ms,
            actor_id=actor_id,
        )

    def stream_query(self, req: SQLQueryRequest, *, actor_id: str) -> Iterator[dict[str, Any]]:
        execution_id = str(uuid.uuid4())
        start = time.perf_counter()
        accumulated: dict[str, Any] = {"user_question": req.question}

        for chunk in sql_analyst.stream({"user_question": req.question}, stream_mode="updates"):
            for node_name, node_output in chunk.items():
                if isinstance(node_output, dict):
                    accumulated.update(node_output)
                yield {"event": "step", "data": {"node": node_name, "status": "completed"}}

        elapsed_ms = round((time.perf_counter() - start) * 1000, 2)
        final_resp = self._build_response(
            execution_id=execution_id,
            req=req,
            state=accumulated,
            elapsed_ms=elapsed_ms,
            actor_id=actor_id,
        )
        yield {"event": "result", "data": final_resp.model_dump()}

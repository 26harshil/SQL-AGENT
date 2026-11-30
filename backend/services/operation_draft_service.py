from __future__ import annotations

import json
import re
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from langgraph.types import Command
from pydantic import BaseModel, Field

from agents.database_operations import database_operations_agent
from backend.config import get_settings
from backend.dependencies.auth import ActorContext
from backend.schemas.db_ops import (
    EditableField,
    OperationDraftRequest,
    OperationDraftResponse,
    OperationExecutionResponse,
    OperationPreviewResponse,
    OperationStageRequest,
)
from backend.services.history_service import ExecutionHistoryService
from backend.services.schema_service import SchemaService
from models.operation_schema import DatabaseOperationPlan
from utils.approval_service import ApprovalService
from utils.audit_logger import redact_parameters
from utils.database import DatabaseUtil
from utils.llm_picks import pick_llm
from utils.sql_guard import SQLGuard


class _DraftLLMOutput(BaseModel):
    target_table: str = Field(default="")
    human_explanation: str = Field(default="")
    needs_clarification: bool = Field(default=False)
    clarification_question: str = Field(default="")
    missing_required_columns: list[str] = Field(default_factory=list)
    where_sql: str = Field(default="", description="Parameterized PostgreSQL WHERE clause without 'WHERE', using %(w_0)s placeholders")
    where_params: dict[str, Any] = Field(default_factory=dict)
    requested_fields: list[str] = Field(default_factory=list, description="For UPDATE: exact column names to edit")
    proposed_values: dict[str, Any] = Field(default_factory=dict, description="Extracted column -> value map")


class OperationDraftService:
    """
    Two-phase controlled mutation orchestrator:
    1) create_draft: NL -> schema introspection + existing record lookup + dynamic form metadata.
    2) stage_operation: structured form values -> deterministic SQL compilation -> database_operations_agent (SQLGuard + ImpactAnalyzer + ApprovalService + interrupt).
    3) approve_operation / cancel_operation: authoritative ApprovalService decision + LangGraph Command(resume=...).
    """

    def __init__(
        self,
        db_path: Optional[Path] = None,
        db_util: Optional[DatabaseUtil] = None,
    ):
        self.db_path = Path(db_path or get_settings().governance_db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.db_util = db_util or DatabaseUtil()
        self.schema_svc = SchemaService(self.db_util)
        self.approval_svc = ApprovalService(db_path=self.db_path)
        self.history_svc = ExecutionHistoryService(db_path=self.db_path)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=5.0, isolation_level=None)
        conn.execute("PRAGMA journal_mode=WAL;")
        return conn

    def _init_schema(self) -> None:
        conn = self._connect()
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS operation_drafts (
                    draft_id       TEXT PRIMARY KEY,
                    operation_type TEXT NOT NULL,
                    actor_id       TEXT NOT NULL,
                    prompt         TEXT NOT NULL,
                    target_table   TEXT NOT NULL,
                    where_sql      TEXT NOT NULL DEFAULT '',
                    where_params   TEXT NOT NULL DEFAULT '{}',
                    existing_json  TEXT NOT NULL DEFAULT '[]',
                    pk_cols_json   TEXT NOT NULL DEFAULT '[]',
                    explanation    TEXT NOT NULL DEFAULT '',
                    created_at     TEXT NOT NULL
                );
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS operation_sessions (
                    operation_id   TEXT PRIMARY KEY,
                    thread_id      TEXT NOT NULL,
                    approval_id    TEXT,
                    actor_id       TEXT NOT NULL,
                    user_request   TEXT NOT NULL,
                    preview_json   TEXT NOT NULL DEFAULT '{}',
                    created_at     TEXT NOT NULL
                );
                """
            )
        finally:
            conn.close()

    def _save_draft(self, data: dict[str, Any]) -> None:
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            conn.execute(
                """
                INSERT INTO operation_drafts (
                    draft_id, operation_type, actor_id, prompt, target_table,
                    where_sql, where_params, existing_json, pk_cols_json, explanation, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    data["draft_id"],
                    data["operation_type"],
                    data["actor_id"],
                    data["prompt"],
                    data["target_table"],
                    data["where_sql"],
                    json.dumps(data["where_params"], default=str),
                    json.dumps(data["existing_records"], default=str),
                    json.dumps(data["pk_cols"], default=str),
                    data["explanation"],
                    datetime.now(timezone.utc).isoformat(),
                ),
            )
            conn.execute("COMMIT;")
        finally:
            conn.close()

    def _get_draft(self, draft_id: str) -> dict[str, Any]:
        conn = self._connect()
        try:
            row = conn.execute(
                """
                SELECT draft_id, operation_type, actor_id, prompt, target_table,
                       where_sql, where_params, existing_json, pk_cols_json, explanation
                FROM operation_drafts WHERE draft_id = ?;
                """,
                (draft_id,),
            ).fetchone()
            if not row:
                raise ValueError(f"Operation draft '{draft_id}' not found.")
            return {
                "draft_id": row[0],
                "operation_type": row[1],
                "actor_id": row[2],
                "prompt": row[3],
                "target_table": row[4],
                "where_sql": row[5],
                "where_params": json.loads(row[6] or "{}"),
                "existing_records": json.loads(row[7] or "[]"),
                "pk_cols": json.loads(row[8] or "[]"),
                "explanation": row[9],
            }
        finally:
            conn.close()

    def _save_session(
        self,
        *,
        operation_id: str,
        thread_id: str,
        approval_id: Optional[str],
        actor_id: str,
        user_request: str,
        preview: dict[str, Any],
    ) -> None:
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            conn.execute(
                """
                INSERT OR REPLACE INTO operation_sessions (
                    operation_id, thread_id, approval_id, actor_id, user_request, preview_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    operation_id,
                    thread_id,
                    approval_id,
                    actor_id,
                    user_request,
                    json.dumps(preview, default=str),
                    datetime.now(timezone.utc).isoformat(),
                ),
            )
            conn.execute("COMMIT;")
        finally:
            conn.close()

    def _get_session(self, operation_id: str) -> dict[str, Any]:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT operation_id, thread_id, approval_id, actor_id, user_request, preview_json FROM operation_sessions WHERE operation_id = ?;",
                (operation_id,),
            ).fetchone()
            if not row:
                raise ValueError(f"Operation '{operation_id}' not found.")
            return {
                "operation_id": row[0],
                "thread_id": row[1],
                "approval_id": row[2],
                "actor_id": row[3],
                "user_request": row[4],
                "preview": json.loads(row[5] or "{}"),
            }
        finally:
            conn.close()

    def _coerce_filter_value(self, col_name: str, raw_val: Any, col_meta: dict[str, Any]) -> Any:
        dtype = (col_meta.get("data_type") or "").lower()
        udt = (col_meta.get("udt_name") or "").lower()
        text = str(raw_val).strip()
        if any(tok in dtype or tok in udt for tok in ("int", "serial")) and "point" not in dtype:
            try:
                return int(text)
            except ValueError as exc:
                raise ValueError(f"Column '{col_name}' expects an integer value, got '{text}'.") from exc
        if any(tok in dtype or tok in udt for tok in ("numeric", "decimal", "real", "double", "float")):
            try:
                return float(text)
            except ValueError as exc:
                raise ValueError(f"Column '{col_name}' expects a numeric value, got '{text}'.") from exc
        if "bool" in dtype or udt == "bool":
            low = text.lower()
            if low in ("true", "t", "1", "yes"):
                return True
            if low in ("false", "f", "0", "no"):
                return False
            raise ValueError(f"Column '{col_name}' expects a boolean (true/false), got '{text}'.")
        return text

    def _build_where_from_filters(
        self,
        filters: dict[str, Any],
        target_table: str,
        tables_meta: dict[str, Any],
    ) -> tuple[str, dict[str, Any], str]:
        cols_meta = tables_meta[target_table]["columns"]
        clauses: list[str] = []
        params: dict[str, Any] = {}
        desc_parts: list[str] = []
        idx = 0
        for raw_col, raw_val in filters.items():
            if raw_val is None or str(raw_val).strip() == "":
                continue
            col = raw_col.lower().strip()
            if col not in cols_meta:
                raise ValueError(f"Unknown column '{raw_col}' on table '{target_table}'.")
            c_meta = cols_meta[col]
            coerced = self._coerce_filter_value(col, raw_val, c_meta)
            pname = f"w_{idx}"
            idx += 1
            dtype = (c_meta.get("data_type") or "").lower()
            if isinstance(coerced, str) and ("char" in dtype or "text" in dtype):
                clauses.append(f"LOWER({col}) = LOWER(%({pname})s)")
            else:
                clauses.append(f"{col} = %({pname})s")
            params[pname] = coerced
            desc_parts.append(f"{col}={coerced!r}")
        if not clauses:
            raise ValueError("Please provide at least one non-empty filter field.")
        return " AND ".join(clauses), params, ", ".join(desc_parts)

    @staticmethod
    def _detect_table_from_prompt(prompt: str, preferred_table: Optional[str], tables_meta: dict[str, Any]) -> str:
        if preferred_table:
            t = preferred_table.lower().strip()
            if t in tables_meta:
                return t
        low = prompt.lower()
        for t_name in tables_meta:
            singular = t_name[:-1] if t_name.endswith("s") and len(t_name) > 2 else t_name
            if re.search(rf"\b(?:{re.escape(t_name)}|{re.escape(singular)})\b", low):
                return t_name
        return ""

    def _try_deterministic_delete_parse(
        self,
        prompt: str,
        preferred_table: Optional[str],
        tables_meta: dict[str, Any],
    ) -> Optional[_DraftLLMOutput]:
        """Fast zero-LLM parser for straightforward field-based DELETE requests."""
        low = prompt.lower()
        # Defer complex comparisons, ranges, joins, or negations to the LLM
        if re.search(r"\b(or|between|before|after|greater|less|older|newer|more than|fewer|not|except|join)\b|[><!]", low):
            return None

        target_table = self._detect_table_from_prompt(prompt, preferred_table, tables_meta)
        if not target_table or target_table not in tables_meta:
            return None

        cols_meta = tables_meta[target_table]["columns"]
        extracted: dict[str, str] = {}

        # 1. Explicit `<column> [= | is | :] <value>` (single token or quoted string)
        # Sort longest column names first so `first_name` / `last_name` match before `name`
        sorted_cols = sorted(cols_meta.keys(), key=len, reverse=True)
        col_alt = "|".join(re.escape(c) for c in sorted_cols)
        kv_pattern = re.compile(
            rf"\b({col_alt})\b\s*(?:=|is|:|\bas\b)?\s*(?:'([^']+)'|\"([^\"]+)\"|([^\s,;]+))",
            re.IGNORECASE,
        )
        for m in kv_pattern.finditer(prompt):
            col = m.group(1).lower()
            val = (m.group(2) or m.group(3) or m.group(4) or "").strip().rstrip(".")
            if not val or val.lower() in {"is", "the", "a", "an", "and", "from", "with", "whose", "where", "to", "in"}:
                continue
            if col not in extracted:
                extracted[col] = val

        # 2. Email anywhere in prompt when table has an `email` column
        if "email" in cols_meta and "email" not in extracted:
            em = re.search(r"([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})", prompt)
            if em:
                extracted["email"] = em.group(1)

        # 3. `name is <First> [<Last>]` when table has `first_name`/`last_name` and no `name` column
        if (
            "name" not in cols_meta
            and "first_name" in cols_meta
            and "first_name" not in extracted
            and "last_name" not in extracted
        ):
            nm = re.search(
                r"\bname\b\s*(?:=|is|:)?\s*(?:'([^']+)'|\"([^\"]+)\"|([A-Za-z][A-Za-z0-9_-]*(?:\s+[A-Za-z][A-Za-z0-9_-]*)?))",
                prompt,
                re.IGNORECASE,
            )
            if nm:
                raw_name = (nm.group(1) or nm.group(2) or nm.group(3) or "").strip()
                parts = [p for p in raw_name.split() if p.lower() not in {"and", "with", "from", "where", "whose"}]
                if len(parts) == 1:
                    extracted["first_name"] = parts[0]
                elif len(parts) >= 2 and "last_name" in cols_meta:
                    extracted["first_name"] = parts[0]
                    extracted["last_name"] = parts[1]

        if not extracted:
            return None

        # Only short-circuit if the prompt looks like a single/conjunctive filter without leftover unknown clauses
        try:
            where_sql, where_params, desc = self._build_where_from_filters(extracted, target_table, tables_meta)
        except ValueError:
            return None

        return _DraftLLMOutput(
            target_table=target_table,
            human_explanation=f"Delete record(s) from '{target_table}' matching {desc}.",
            needs_clarification=False,
            where_sql=where_sql,
            where_params=where_params,
        )

    def create_draft(self, req: OperationDraftRequest, *, actor: ActorContext) -> OperationDraftResponse:
        meta = self.db_util.get_mutation_metadata("public")
        tables_meta = meta.get("tables", {})
        draft_id = str(uuid.uuid4())

        clean_filters = {
            k: v for k, v in (req.filters or {}).items()
            if v is not None and str(v).strip() != ""
        }

        parsed: Optional[_DraftLLMOutput] = None
        target_table = (req.table_name or "").lower().strip()

        if clean_filters and target_table:
            if target_table not in tables_meta:
                return OperationDraftResponse(
                    draft_id=draft_id,
                    operation_type=req.operation_type,
                    target_table=target_table,
                    needs_clarification=True,
                    clarification_question=f"Table '{target_table}' was not found in schema 'public'.",
                )
            try:
                where_sql, where_params, desc = self._build_where_from_filters(clean_filters, target_table, tables_meta)
            except ValueError as exc:
                return OperationDraftResponse(
                    draft_id=draft_id,
                    operation_type=req.operation_type,
                    target_table=target_table,
                    needs_clarification=True,
                    clarification_question=str(exc),
                )
            parsed = _DraftLLMOutput(
                target_table=target_table,
                human_explanation=req.prompt.strip() or f"{req.operation_type} record(s) in '{target_table}' matching {desc}.",
                needs_clarification=False,
                where_sql=where_sql,
                where_params=where_params,
            )
        elif req.operation_type == "DELETE" and req.prompt.strip():
            parsed = self._try_deterministic_delete_parse(req.prompt, req.table_name, tables_meta)

        if parsed is None:
            llm = pick_llm("medium").with_structured_output(_DraftLLMOutput)
            table_hint = f"Preferred target table: {req.table_name}" if req.table_name else ""
            prompt = f"""
You are a PostgreSQL schema-aware operation parser for {req.operation_type}.
Given the schema and user request, extract structured fields WITHOUT executing anything.
{table_hint}

SCHEMA:
{meta.get("prompt_context", "")}

RULES:
- Identify `target_table` (must exist in schema).
- Use ONLY exact column names from the target table schema (e.g. `users` has `first_name` and `last_name`, NOT `name`). If the user says `name Harshil Solanki`, map it to `LOWER(first_name) = LOWER(%(w_0)s) AND LOWER(last_name) = LOWER(%(w_1)s)`. If only one name is given (e.g. `name Harshil`), map it to `LOWER(first_name) = LOWER(%(w_0)s)`.
- For UPDATE / DELETE: provide a parameterized PostgreSQL `where_sql` (without the keyword WHERE, using %(w_0)s placeholders) and `where_params` to locate the target record(s). Use `LOWER(col) = LOWER(%(w_i)s)` for text columns so matching is case-insensitive, and `col = %(w_i)s` for numeric/boolean/date columns. Never use OR or literal values in `where_sql`. If target record criteria are missing/ambiguous, set `needs_clarification=True` and ask `clarification_question`.
- For UPDATE: list ONLY the column names the user asked to modify in `requested_fields`, and put any extracted new values in `proposed_values`.
- For INSERT: put any extracted column values in `proposed_values`. Do NOT invent values for missing fields; the UI form will collect them.
- Provide a concise `human_explanation`.

USER REQUEST:
{req.prompt}
""".strip()
            parsed = llm.invoke(prompt)

        target_table = (req.table_name or parsed.target_table or "").lower().strip()

        if parsed.needs_clarification or not target_table or target_table not in tables_meta:
            q = parsed.clarification_question or f"Please specify a valid target table and criteria for this {req.operation_type} request."
            return OperationDraftResponse(
                draft_id=draft_id,
                operation_type=req.operation_type,
                target_table=target_table,
                needs_clarification=True,
                clarification_question=q,
                missing_required_columns=parsed.missing_required_columns,
            )

        table_detail = self.schema_svc.get_table_detail(target_table, include_sample=False, metadata=meta)
        fk_options_by_col: dict[str, list[Any]] = {}
        if req.operation_type in ("INSERT", "UPDATE"):
            for col in table_detail.columns:
                if col.foreign_key is not None:
                    fk_options_by_col[col.name] = self.schema_svc.lookup_fk_options(
                        col.foreign_key.target_table, limit=25
                    )

        existing_records: list[dict[str, Any]] = []
        if req.operation_type in ("UPDATE", "DELETE"):
            if not parsed.where_sql.strip():
                return OperationDraftResponse(
                    draft_id=draft_id,
                    operation_type=req.operation_type,
                    target_table=target_table,
                    needs_clarification=True,
                    clarification_question=f"Please specify which record(s) in '{target_table}' should be modified.",
                )
            lookup_sql = f'SELECT * FROM public."{target_table}" WHERE {parsed.where_sql} LIMIT 101;'
            # Substitute parameters safely via psycopg2 cursor in read-only mode
            conn = self.db_util.get_connection()
            try:
                with conn.cursor() as cur:
                    cur.execute("SET TRANSACTION READ ONLY;")
                    cur.execute("SET LOCAL statement_timeout = '5s';")
                    cur.execute(lookup_sql, parsed.where_params)
                    cols = [d[0] for d in (cur.description or [])]
                    existing_records = [
                        {c: self.db_util._json_safe(v) for c, v in zip(cols, r)}
                        for r in cur.fetchall()
                    ]
            except Exception as exc:
                return OperationDraftResponse(
                    draft_id=draft_id,
                    operation_type=req.operation_type,
                    target_table=target_table,
                    needs_clarification=True,
                    clarification_question=(
                        f"Could not look up records in '{target_table}' with those criteria ({exc}). "
                        "Try selecting the table and using the column filter fields."
                    ),
                )
            finally:
                conn.rollback()
                conn.close()

            if not existing_records:
                return OperationDraftResponse(
                    draft_id=draft_id,
                    operation_type=req.operation_type,
                    target_table=target_table,
                    needs_clarification=True,
                    clarification_question=f"No matching records found in '{target_table}' for that condition.",
                )

        editable_fields: list[EditableField] = []
        col_map = {c.name: c for c in table_detail.columns}
        if req.operation_type == "UPDATE":
            req_cols = [c.lower() for c in parsed.requested_fields if c.lower() in col_map and not col_map[c.lower()].is_primary_key and not col_map[c.lower()].is_generated]
            if not req_cols:
                req_cols = [c.name for c in table_detail.columns if not c.is_primary_key and not c.is_generated]
            first_row = existing_records[0] if existing_records else {}
            for cname in req_cols:
                c = col_map[cname]
                editable_fields.append(
                    EditableField(
                        name=c.name,
                        data_type=c.data_type,
                        udt_name=c.udt_name,
                        is_nullable=c.is_nullable,
                        has_default=c.has_default,
                        column_default=c.column_default,
                        is_primary_key=c.is_primary_key,
                        is_unique=c.is_unique,
                        current_value=first_row.get(c.name),
                        proposed_value=parsed.proposed_values.get(c.name, first_row.get(c.name)),
                        foreign_key_table=c.foreign_key.target_table if c.foreign_key else None,
                        fk_options=fk_options_by_col.get(c.name, []),
                    )
                )
        elif req.operation_type == "INSERT":
            for c in table_detail.columns:
                if c.is_generated:
                    continue
                is_serial_pk = c.is_primary_key and c.column_default and "nextval(" in c.column_default
                if is_serial_pk:
                    continue
                editable_fields.append(
                    EditableField(
                        name=c.name,
                        data_type=c.data_type,
                        udt_name=c.udt_name,
                        is_nullable=c.is_nullable,
                        has_default=c.has_default,
                        column_default=c.column_default,
                        is_primary_key=c.is_primary_key,
                        is_unique=c.is_unique,
                        current_value=None,
                        proposed_value=parsed.proposed_values.get(c.name),
                        foreign_key_table=c.foreign_key.target_table if c.foreign_key else None,
                        fk_options=fk_options_by_col.get(c.name, []),
                    )
                )

        self._save_draft(
            {
                "draft_id": draft_id,
                "operation_type": req.operation_type,
                "actor_id": actor.actor_id,
                "prompt": req.prompt.strip() or parsed.human_explanation,
                "target_table": target_table,
                "where_sql": parsed.where_sql,
                "where_params": parsed.where_params,
                "existing_records": existing_records,
                "pk_cols": table_detail.primary_keys,
                "explanation": parsed.human_explanation or req.prompt,
            }
        )

        return OperationDraftResponse(
            draft_id=draft_id,
            operation_type=req.operation_type,
            target_table=target_table,
            human_explanation=parsed.human_explanation or req.prompt,
            needs_clarification=False,
            existing_records=existing_records,
            primary_key_columns=table_detail.primary_keys,
            editable_fields=editable_fields,
            all_columns=table_detail.columns,
            fk_options_by_column=fk_options_by_col,
        )

    def _compile_plan(self, draft: dict[str, Any], req: OperationStageRequest, schema_metadata: dict[str, Any]) -> DatabaseOperationPlan:
        op_type = draft["operation_type"]
        table = draft["target_table"]
        t_meta = schema_metadata["tables"][table]
        valid_cols = t_meta["columns"]
        pk_cols = t_meta.get("primary_keys") or list(valid_cols.keys())[:1]
        returning_clause = ", ".join(pk_cols) if pk_cols else "*"

        params: dict[str, Any] = {}
        if op_type == "INSERT":
            clean_items = {
                k: v for k, v in req.field_values.items()
                if k in valid_cols and not valid_cols[k].get("is_generated") and v is not None and v != ""
            }
            if not clean_items:
                raise ValueError("No valid column values provided for INSERT.")
            cols_sql = ", ".join(clean_items.keys())
            vals_sql = ", ".join(f"%(p_{i})s" for i in range(len(clean_items)))
            for i, (_k, v) in enumerate(clean_items.items()):
                params[f"p_{i}"] = v
            sql = f"INSERT INTO {table} ({cols_sql}) VALUES ({vals_sql}) RETURNING {returning_clause}"
            return DatabaseOperationPlan(
                operation_type="INSERT",
                target_table=table,
                sql=sql,
                parameters=params,
                human_explanation=draft["explanation"],
            )

        # Build conjunctive WHERE from selected_pks or draft where_sql
        where_sql = ""
        if req.selected_pks:
            if len(req.selected_pks) == 1:
                pk_dict = req.selected_pks[0]
                clauses = []
                for idx, (pk_k, pk_v) in enumerate(pk_dict.items()):
                    if pk_k not in valid_cols:
                        raise ValueError(f"Invalid PK column '{pk_k}'.")
                    pname = f"w_pk_{idx}"
                    clauses.append(f"{pk_k} = %({pname})s")
                    params[pname] = pk_v
                where_sql = " AND ".join(clauses)
            else:
                # Multiple selected single-column PKs via IN (...)
                if len(pk_cols) != 1:
                    raise ValueError("Batch selection requires single-column primary key.")
                pk_col = pk_cols[0]
                in_phs = []
                for idx, pk_dict in enumerate(req.selected_pks):
                    pname = f"w_pk_{idx}"
                    in_phs.append(f"%({pname})s")
                    params[pname] = pk_dict[pk_col]
                where_sql = f"{pk_col} IN ({', '.join(in_phs)})"
        else:
            where_sql = draft["where_sql"]
            params.update(draft["where_params"])

        if op_type == "UPDATE":
            clean_updates = {
                k: v for k, v in req.field_values.items()
                if k in valid_cols and k not in pk_cols and not valid_cols[k].get("is_generated")
            }
            if not clean_updates:
                raise ValueError("No editable fields provided for UPDATE.")
            set_clauses = []
            for i, (col, val) in enumerate(clean_updates.items()):
                pname = f"u_{i}"
                set_clauses.append(f"{col} = %({pname})s")
                params[pname] = val
            sql = f"UPDATE {table} SET {', '.join(set_clauses)} WHERE {where_sql} RETURNING {returning_clause}"
            return DatabaseOperationPlan(
                operation_type="UPDATE",
                target_table=table,
                sql=sql,
                parameters=params,
                human_explanation=draft["explanation"],
            )

        # DELETE
        sql = f"DELETE FROM {table} WHERE {where_sql} RETURNING {returning_clause}"
        return DatabaseOperationPlan(
            operation_type="DELETE",
            target_table=table,
            sql=sql,
            parameters=params,
            human_explanation=draft["explanation"],
        )

    def stage_operation(self, req: OperationStageRequest, *, actor: ActorContext) -> OperationPreviewResponse:
        draft = self._get_draft(req.draft_id)
        schema_metadata = self.db_util.get_mutation_metadata("public")
        compiled_plan = self._compile_plan(draft, req, schema_metadata)

        operation_id = str(uuid.uuid4())
        thread_id = str(uuid.uuid4())
        config = {"configurable": {"thread_id": thread_id}}

        result = database_operations_agent.invoke(
            {
                "operation_id": operation_id,
                "thread_id": thread_id,
                "user_question": draft["prompt"],
                "requested_by": actor.actor_id,
                "auth_mode": actor.auth_mode,
                "schema_metadata": schema_metadata,
                "schema_context": schema_metadata.get("prompt_context", ""),
                "plan": compiled_plan,
            },
            config=config,
        )

        if "__interrupt__" in result:
            payload = result["__interrupt__"][0].value
            preview = OperationPreviewResponse(
                operation_id=operation_id,
                thread_id=thread_id,
                approval_id=payload.get("approval_id"),
                plan_hash=payload.get("plan_hash"),
                operation_type=payload.get("operation_type", compiled_plan.operation_type),
                target_table=payload.get("target_table", compiled_plan.target_table),
                status="PENDING_APPROVAL",
                normalized_sql=payload.get("normalized_sql", ""),
                redacted_parameters=redact_parameters(payload.get("parameters", {})),
                human_explanation=payload.get("human_explanation", ""),
                risk_level=payload.get("risk_level", "MEDIUM"),
                affected_row_count=int(payload.get("affected_row_count", 0)),
                approved_max_rows=int(payload.get("approved_max_rows", 0)),
                expires_at=payload.get("expires_at"),
                impact_summary=payload.get("impact_summary", ""),
                before_after_diff=payload.get("before_after_diff", []),
                preview_records=payload.get("preview_records", []),
                proposed_insert_records=payload.get("proposed_insert_records", []),
                foreign_key_warnings=payload.get("foreign_key_warnings", []),
                sql_guard_passed=True,
                sql_guard_reason="Passed deterministic AST validation.",
            )
            self._save_session(
                operation_id=operation_id,
                thread_id=thread_id,
                approval_id=preview.approval_id,
                actor_id=actor.actor_id,
                user_request=draft["prompt"],
                preview=preview.model_dump(),
            )
            return preview

        err_msg = result.get("error") or result.get("final_answer") or "Operation blocked before approval."
        val_res = result.get("validation_result")
        impact = result.get("impact_analysis")
        return OperationPreviewResponse(
            operation_id=operation_id,
            thread_id=thread_id,
            operation_type=compiled_plan.operation_type,
            target_table=compiled_plan.target_table,
            status="BLOCKED",
            normalized_sql=getattr(val_res, "normalized_sql", None) or compiled_plan.sql,
            redacted_parameters=redact_parameters(compiled_plan.parameters),
            human_explanation=compiled_plan.human_explanation,
            blocked_reasons=getattr(impact, "blocked_reasons", []) or [err_msg],
            sql_guard_passed=bool(getattr(val_res, "is_safe", False)) if val_res else False,
            sql_guard_reason=getattr(val_res, "reason", err_msg) if val_res else err_msg,
        )

    def get_operation_status(self, operation_id: str) -> OperationPreviewResponse:
        sess = self._get_session(operation_id)
        preview = OperationPreviewResponse(**sess["preview"])
        if preview.approval_id:
            rec = self.approval_svc.get_approval(preview.approval_id)
            if rec.status == "PENDING":
                preview.status = "PENDING_APPROVAL"
            elif rec.status in ("REJECTED", "EXPIRED", "FAILED"):
                preview.status = "BLOCKED"
        return preview

    def approve_operation(
        self,
        operation_id: str,
        *,
        approval_id: str,
        plan_hash: str,
        actor: ActorContext,
    ) -> OperationExecutionResponse:
        sess = self._get_session(operation_id)
        rec = self.approval_svc.get_approval(approval_id)
        if rec.operation_id != operation_id or rec.plan_hash != plan_hash:
            raise PermissionError("Approval ID or plan hash does not match operation.")

        self.approval_svc.approve_request(
            approval_id,
            actor.actor_id,
            actor_roles=actor.roles,
            auth_mode=actor.auth_mode,
        )
        resumed = database_operations_agent.invoke(
            Command(
                resume={
                    "approval_id": approval_id,
                    "decision": "APPROVE",
                    "actor_id": actor.actor_id,
                }
            ),
            config={"configurable": {"thread_id": sess["thread_id"]}},
        )
        exec_res = resumed.get("execution_result")
        status_str = getattr(exec_res, "status", "FAILED")
        success = bool(getattr(exec_res, "success", False))
        affected = int(getattr(exec_res, "affected_rows", 0))
        returned = getattr(exec_res, "returned_records", []) or []
        message = getattr(exec_res, "message", resumed.get("final_answer", ""))

        self.history_svc.record(
            execution_id=operation_id,
            category="MUTATION",
            operation_type=rec.operation_type,
            actor_id=actor.actor_id,
            user_request=sess["user_request"],
            target_name=rec.target_table,
            status="SUCCESS" if success else "FAILED",
            affected_rows=affected,
            approval_id=approval_id,
            summary=message,
        )
        return OperationExecutionResponse(
            success=success,
            status=status_str,
            operation_id=operation_id,
            approval_id=approval_id,
            operation_type=rec.operation_type,
            target_table=rec.target_table,
            affected_rows=affected,
            returned_records=returned,
            message=message,
            audit_reference=approval_id,
        )

    def cancel_operation(
        self,
        operation_id: str,
        *,
        approval_id: str,
        reason: str,
        actor: ActorContext,
    ) -> OperationExecutionResponse:
        sess = self._get_session(operation_id)
        rec = self.approval_svc.get_approval(approval_id)
        if rec.operation_id != operation_id:
            raise PermissionError("Approval ID does not match operation.")

        self.approval_svc.reject_request(
            approval_id,
            actor.actor_id,
            reason=reason,
            actor_roles=actor.roles,
            auth_mode=actor.auth_mode,
        )
        resumed = database_operations_agent.invoke(
            Command(
                resume={
                    "approval_id": approval_id,
                    "decision": "REJECT",
                    "actor_id": actor.actor_id,
                }
            ),
            config={"configurable": {"thread_id": sess["thread_id"]}},
        )
        exec_res = resumed.get("execution_result")
        message = getattr(exec_res, "message", "Operation cancelled by operator.")
        self.history_svc.record(
            execution_id=operation_id,
            category="MUTATION",
            operation_type=rec.operation_type,
            actor_id=actor.actor_id,
            user_request=sess["user_request"],
            target_name=rec.target_table,
            status="CANCELLED",
            affected_rows=0,
            approval_id=approval_id,
            summary=message,
        )
        return OperationExecutionResponse(
            success=False,
            status="REJECTED",
            operation_id=operation_id,
            approval_id=approval_id,
            operation_type=rec.operation_type,
            target_table=rec.target_table,
            affected_rows=0,
            message=message,
            audit_reference=approval_id,
        )

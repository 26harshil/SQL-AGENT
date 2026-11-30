from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from models.approval_schema import AuditEvent


SENSITIVE_KEY_TOKENS = (
    "password",
    "passwd",
    "secret",
    "token",
    "api_key",
    "apikey",
    "mac",
    "ssn",
    "card",
    "cvv",
    "auth",
)


def redact_parameters(params: dict[str, Any]) -> dict[str, Any]:
    """Redact sensitive parameter values and cap oversized strings before audit persistence."""

    def _redact(obj: Any, key_hint: str = "") -> Any:
        lower_key = key_hint.lower()
        if any(tok in lower_key for tok in SENSITIVE_KEY_TOKENS):
            return "***REDACTED***"
        if isinstance(obj, dict):
            return {str(k): _redact(v, str(k)) for k, v in obj.items()}
        if isinstance(obj, list):
            return [_redact(item, key_hint) for item in obj]
        if isinstance(obj, str) and len(obj) > 500:
            return obj[:500] + "...[truncated]"
        return obj

    return _redact(params or {})


class AuditLogger:
    """Durable, append-only SQLite audit log for all mutation attempts and outcomes."""

    def __init__(self, db_path: str | Path = "data/governance.db"):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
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
                CREATE TABLE IF NOT EXISTS mutation_audit_log (
                    event_id            TEXT PRIMARY KEY,
                    operation_id        TEXT NOT NULL,
                    approval_id         TEXT,
                    actor_id            TEXT NOT NULL,
                    auth_mode           TEXT NOT NULL,
                    user_request        TEXT NOT NULL,
                    operation_type      TEXT NOT NULL,
                    target_table        TEXT NOT NULL,
                    normalized_sql      TEXT NOT NULL,
                    plan_hash           TEXT NOT NULL,
                    redacted_parameters TEXT NOT NULL,
                    status              TEXT NOT NULL,
                    affected_rows       INTEGER NOT NULL,
                    success             INTEGER NOT NULL,
                    error_details       TEXT NOT NULL,
                    transaction_outcome TEXT NOT NULL,
                    created_at          TEXT NOT NULL
                );
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_audit_created_at ON mutation_audit_log(created_at DESC);"
            )
        finally:
            conn.close()

    def log_event(
        self,
        *,
        operation_id: str,
        status: str,
        approval_id: str | None = None,
        actor_id: str = "",
        auth_mode: str = "demo_unauthenticated",
        user_request: str = "",
        operation_type: str = "",
        target_table: str = "",
        normalized_sql: str = "",
        plan_hash: str = "",
        parameters: dict[str, Any] | None = None,
        affected_rows: int = 0,
        success: bool = False,
        error_details: str = "",
        transaction_outcome: str = "",
    ) -> AuditEvent:
        event = AuditEvent(
            event_id=str(uuid.uuid4()),
            operation_id=operation_id,
            approval_id=approval_id,
            actor_id=actor_id,
            auth_mode=auth_mode,
            user_request=user_request,
            operation_type=operation_type,
            target_table=target_table,
            normalized_sql=normalized_sql,
            plan_hash=plan_hash,
            redacted_parameters=redact_parameters(parameters or {}),
            status=status,
            affected_rows=max(0, int(affected_rows)),
            success=bool(success),
            error_details=error_details,
            transaction_outcome=transaction_outcome,
            created_at=datetime.now(timezone.utc),
        )
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            conn.execute(
                """
                INSERT INTO mutation_audit_log (
                    event_id, operation_id, approval_id, actor_id, auth_mode,
                    user_request, operation_type, target_table, normalized_sql,
                    plan_hash, redacted_parameters, status, affected_rows,
                    success, error_details, transaction_outcome, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    event.event_id,
                    event.operation_id,
                    event.approval_id,
                    event.actor_id,
                    event.auth_mode,
                    event.user_request,
                    event.operation_type,
                    event.target_table,
                    event.normalized_sql,
                    event.plan_hash,
                    json.dumps(event.redacted_parameters, sort_keys=True, default=str),
                    event.status,
                    event.affected_rows,
                    1 if event.success else 0,
                    event.error_details,
                    event.transaction_outcome,
                    event.created_at.isoformat(),
                ),
            )
            conn.execute("COMMIT;")
            return event
        except Exception:
            conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    def list_recent_events(self, limit: int = 50) -> list[AuditEvent]:
        conn = self._connect()
        try:
            cur = conn.execute(
                """
                SELECT event_id, operation_id, approval_id, actor_id, auth_mode,
                       user_request, operation_type, target_table, normalized_sql,
                       plan_hash, redacted_parameters, status, affected_rows,
                       success, error_details, transaction_outcome, created_at
                FROM mutation_audit_log
                ORDER BY created_at DESC
                LIMIT ?;
                """,
                (limit,),
            )
            events: list[AuditEvent] = []
            for row in cur.fetchall():
                events.append(
                    AuditEvent(
                        event_id=row[0],
                        operation_id=row[1],
                        approval_id=row[2],
                        actor_id=row[3],
                        auth_mode=row[4],
                        user_request=row[5],
                        operation_type=row[6],
                        target_table=row[7],
                        normalized_sql=row[8],
                        plan_hash=row[9],
                        redacted_parameters=json.loads(row[10] or "{}"),
                        status=row[11],
                        affected_rows=row[12],
                        success=bool(row[13]),
                        error_details=row[14],
                        transaction_outcome=row[15],
                        created_at=datetime.fromisoformat(row[16]),
                    )
                )
            return events
        finally:
            conn.close()

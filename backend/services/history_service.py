from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from backend.config import get_settings


class ExecutionHistoryService:
    """
    Unified execution history store in data/governance.db tracking SELECT queries,
    database mutations (INSERT/UPDATE/DELETE), and ETL jobs.
    """

    def __init__(self, db_path: Optional[Path] = None):
        self.db_path = Path(db_path or get_settings().governance_db_path)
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
                CREATE TABLE IF NOT EXISTS execution_history (
                    execution_id   TEXT PRIMARY KEY,
                    category       TEXT NOT NULL, -- 'SQL' | 'MUTATION' | 'ETL'
                    operation_type TEXT NOT NULL, -- 'SELECT' | 'INSERT' | 'UPDATE' | 'DELETE' | 'EXTRACT' | 'TRANSFORM'
                    actor_id       TEXT NOT NULL,
                    user_request   TEXT NOT NULL,
                    target_name    TEXT NOT NULL DEFAULT '',
                    status         TEXT NOT NULL, -- 'SUCCESS' | 'FAILED' | 'REJECTED' | 'PENDING_APPROVAL' | 'CANCELLED'
                    duration_ms    REAL NOT NULL DEFAULT 0,
                    affected_rows  INTEGER NOT NULL DEFAULT 0,
                    approval_id    TEXT,
                    summary        TEXT NOT NULL DEFAULT '',
                    metadata_json  TEXT NOT NULL DEFAULT '{}',
                    created_at     TEXT NOT NULL
                );
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_exec_hist_created ON execution_history(created_at DESC);"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_exec_hist_cat_status ON execution_history(category, status);"
            )
        finally:
            conn.close()

    def record(
        self,
        *,
        category: str,
        operation_type: str,
        actor_id: str,
        user_request: str,
        status: str,
        target_name: str = "",
        duration_ms: float = 0.0,
        affected_rows: int = 0,
        approval_id: Optional[str] = None,
        summary: str = "",
        metadata: Optional[dict[str, Any]] = None,
        execution_id: Optional[str] = None,
    ) -> str:
        exec_id = execution_id or str(uuid.uuid4())
        now_iso = datetime.now(timezone.utc).isoformat()
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            conn.execute(
                """
                INSERT INTO execution_history (
                    execution_id, category, operation_type, actor_id, user_request,
                    target_name, status, duration_ms, affected_rows, approval_id,
                    summary, metadata_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    exec_id,
                    category,
                    operation_type,
                    actor_id,
                    user_request,
                    target_name,
                    status,
                    float(duration_ms),
                    int(affected_rows),
                    approval_id,
                    summary,
                    json.dumps(metadata or {}, default=str),
                    now_iso,
                ),
            )
            conn.execute("COMMIT;")
            return exec_id
        except Exception:
            conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    def list_history(
        self,
        *,
        operation_type: Optional[str] = None,
        status: Optional[str] = None,
        table: Optional[str] = None,
        category: Optional[str] = None,
        page: int = 1,
        page_size: int = 25,
    ) -> dict[str, Any]:
        safe_size = max(1, min(int(page_size), 100))
        safe_page = max(1, int(page))
        offset = (safe_page - 1) * safe_size

        clauses: list[str] = []
        params: list[Any] = []
        if operation_type:
            clauses.append("operation_type = ?")
            params.append(operation_type.upper())
        if status:
            clauses.append("status = ?")
            params.append(status.upper())
        if category:
            clauses.append("category = ?")
            params.append(category.upper())
        if table:
            clauses.append("lower(target_name) = ?")
            params.append(table.lower())

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        conn = self._connect()
        try:
            total = conn.execute(
                f"SELECT COUNT(*) FROM execution_history {where_sql};", params
            ).fetchone()[0]
            rows = conn.execute(
                f"""
                SELECT execution_id, category, operation_type, actor_id, user_request,
                       target_name, status, duration_ms, affected_rows, approval_id,
                       summary, metadata_json, created_at
                FROM execution_history
                {where_sql}
                ORDER BY created_at DESC
                LIMIT ? OFFSET ?;
                """,
                params + [safe_size, offset],
            ).fetchall()

            items = [
                {
                    "execution_id": r[0],
                    "category": r[1],
                    "operation_type": r[2],
                    "actor_id": r[3],
                    "user_request": r[4],
                    "target_name": r[5],
                    "status": r[6],
                    "duration_ms": r[7],
                    "affected_rows": r[8],
                    "approval_id": r[9],
                    "summary": r[10],
                    "metadata": json.loads(r[11] or "{}"),
                    "created_at": r[12],
                }
                for r in rows
            ]
            return {
                "items": items,
                "total": int(total),
                "page": safe_page,
                "page_size": safe_size,
            }
        finally:
            conn.close()

    def get_dashboard_metrics(self, days: int = 7) -> dict[str, Any]:
        safe_days = max(1, min(int(days), 90))
        since_iso = (datetime.now(timezone.utc) - timedelta(days=safe_days)).isoformat()
        conn = self._connect()
        try:
            total_sql = conn.execute(
                "SELECT COUNT(*) FROM execution_history WHERE category IN ('SQL', 'MUTATION');"
            ).fetchone()[0]
            successful_queries = conn.execute(
                "SELECT COUNT(*) FROM execution_history WHERE category IN ('SQL', 'MUTATION') AND status = 'SUCCESS';"
            ).fetchone()[0]
            etl_completed = conn.execute(
                "SELECT COUNT(*) FROM execution_history WHERE category = 'ETL' AND status = 'SUCCESS';"
            ).fetchone()[0]

            rows = conn.execute(
                """
                SELECT substr(created_at, 1, 10) AS day,
                       SUM(CASE WHEN category IN ('SQL', 'MUTATION') THEN 1 ELSE 0 END) AS sql_count,
                       SUM(CASE WHEN category = 'ETL' THEN 1 ELSE 0 END) AS etl_count
                FROM execution_history
                WHERE created_at >= ?
                GROUP BY day
                ORDER BY day ASC;
                """,
                (since_iso,),
            ).fetchall()
            activity = [
                {"date": r[0], "sql": int(r[1] or 0), "etl": int(r[2] or 0)}
                for r in rows
            ]
            return {
                "total_sql_executions": int(total_sql),
                "successful_queries": int(successful_queries),
                "etl_jobs_completed": int(etl_completed),
                "activity_series": activity,
            }
        finally:
            conn.close()

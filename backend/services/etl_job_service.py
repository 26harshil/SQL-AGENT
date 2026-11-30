from __future__ import annotations

import ipaddress
import json
import socket
import sqlite3
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse

import pandas as pd

from backend.config import get_settings
from backend.schemas.etl import (
    DatasetInfo,
    DatasetPreviewResponse,
    ETLExtractRequest,
    ETLJobStatusResponse,
    ETLTransformRequest,
)
from backend.services.history_service import ExecutionHistoryService
from utils.etl_tools import ETLTools
from utils.llm_picks import pick_llm
from utils.python_guard import PythonGuard

_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="sql-agent-etl")


def validate_public_http_url(url: str) -> None:
    """Block SSRF against loopback, private RFC1918, and link-local metadata endpoints."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("Only public http:// or https:// URLs are permitted.")
    hostname = parsed.hostname.lower()
    if hostname in ("localhost", "127.0.0.1", "::1"):
        raise PermissionError("Loopback URLs are forbidden for ETL extraction.")

    try:
        addr_infos = socket.getaddrinfo(hostname, None)
    except socket.gaierror as exc:
        raise ValueError(f"Could not resolve hostname '{hostname}': {exc}") from exc

    for info in addr_infos:
        ip_str = info[4][0]
        ip_obj = ipaddress.ip_address(ip_str)
        if ip_obj.is_private or ip_obj.is_loopback or ip_obj.is_link_local or ip_obj.is_multicast or ip_obj.is_reserved:
            raise PermissionError(f"Target IP '{ip_str}' is in a restricted network range.")


class ETLJobService:
    """Manages opaque dataset registry and background/sandboxed ETL jobs."""

    def __init__(
        self,
        db_path: Optional[Path] = None,
        workspace_root: Optional[Path] = None,
    ):
        settings = get_settings()
        self.db_path = Path(db_path or settings.governance_db_path)
        self.workspace_root = Path(workspace_root or settings.etl_workspace_root).resolve()
        self.extracts_dir = (self.workspace_root / "extracts").resolve()
        self.outputs_dir = (self.workspace_root / "outputs").resolve()
        self.extracts_dir.mkdir(parents=True, exist_ok=True)
        self.outputs_dir.mkdir(parents=True, exist_ok=True)
        self.history = ExecutionHistoryService(self.db_path)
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
                CREATE TABLE IF NOT EXISTS etl_datasets (
                    dataset_id    TEXT PRIMARY KEY,
                    name          TEXT NOT NULL,
                    format        TEXT NOT NULL,
                    relative_path TEXT NOT NULL,
                    row_count     INTEGER NOT NULL DEFAULT 0,
                    columns_json  TEXT NOT NULL DEFAULT '[]',
                    source_type   TEXT NOT NULL,
                    created_at    TEXT NOT NULL
                );
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS etl_jobs (
                    job_id              TEXT PRIMARY KEY,
                    job_type            TEXT NOT NULL,
                    actor_id            TEXT NOT NULL,
                    status              TEXT NOT NULL,
                    current_step        TEXT NOT NULL,
                    generated_code      TEXT NOT NULL DEFAULT '',
                    python_guard_passed INTEGER,
                    python_guard_reason TEXT NOT NULL DEFAULT '',
                    sandbox_status      TEXT NOT NULL DEFAULT '',
                    sandbox_stdout      TEXT NOT NULL DEFAULT '',
                    before_row_count    INTEGER,
                    after_row_count     INTEGER,
                    output_dataset_id   TEXT,
                    error               TEXT,
                    created_at          TEXT NOT NULL,
                    completed_at        TEXT
                );
                """
            )
        finally:
            conn.close()

    def _resolve_safe_path(self, relative_path: str) -> Path:
        candidate = (self.workspace_root / relative_path).resolve()
        if not candidate.is_relative_to(self.workspace_root):
            raise PermissionError("Path traversal outside ETL workspace is forbidden.")
        return candidate

    @staticmethod
    def _read_df(path: Path, fmt: str) -> pd.DataFrame:
        if fmt == "csv":
            return pd.read_csv(path)
        if fmt == "json":
            return pd.read_json(path)
        if fmt in ("parquet", "pq"):
            return pd.read_parquet(path)
        raise ValueError(f"Unsupported format: {fmt}")

    def _register_dataset(
        self,
        *,
        name: str,
        fmt: str,
        abs_path: Path,
        source_type: str,
    ) -> str:
        rel_path = str(abs_path.resolve().relative_to(self.workspace_root))
        df = self._read_df(abs_path, fmt)
        dataset_id = str(uuid.uuid4())
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            conn.execute(
                """
                INSERT INTO etl_datasets (
                    dataset_id, name, format, relative_path, row_count, columns_json, source_type, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    dataset_id,
                    name,
                    fmt,
                    rel_path,
                    int(len(df)),
                    json.dumps([str(c) for c in df.columns]),
                    source_type,
                    datetime.now(timezone.utc).isoformat(),
                ),
            )
            conn.execute("COMMIT;")
            return dataset_id
        finally:
            conn.close()

    def list_datasets(self) -> list[DatasetInfo]:
        conn = self._connect()
        try:
            rows = conn.execute(
                """
                SELECT dataset_id, name, format, row_count, columns_json, source_type, created_at
                FROM etl_datasets ORDER BY created_at DESC;
                """
            ).fetchall()
            return [
                DatasetInfo(
                    dataset_id=r[0],
                    name=r[1],
                    format=r[2],
                    row_count=int(r[3]),
                    columns=json.loads(r[4] or "[]"),
                    source_type=r[5],
                    created_at=r[6],
                )
                for r in rows
            ]
        finally:
            conn.close()

    def get_dataset_path(self, dataset_id: str) -> tuple[DatasetInfo, Path]:
        conn = self._connect()
        try:
            row = conn.execute(
                """
                SELECT dataset_id, name, format, relative_path, row_count, columns_json, source_type, created_at
                FROM etl_datasets WHERE dataset_id = ?;
                """,
                (dataset_id,),
            ).fetchone()
            if not row:
                raise ValueError(f"Dataset '{dataset_id}' not found.")
            info = DatasetInfo(
                dataset_id=row[0],
                name=row[1],
                format=row[2],
                row_count=int(row[4]),
                columns=json.loads(row[5] or "[]"),
                source_type=row[6],
                created_at=row[7],
            )
            abs_path = self._resolve_safe_path(row[3])
            if not abs_path.is_file():
                raise ValueError(f"Dataset file for '{dataset_id}' is missing.")
            return info, abs_path
        finally:
            conn.close()

    def preview_dataset(self, dataset_id: str, limit: int = 50) -> DatasetPreviewResponse:
        info, path = self.get_dataset_path(dataset_id)
        df = self._read_df(path, info.format)
        safe_limit = max(1, min(int(limit), 200))
        head_df = df.head(safe_limit)
        records = json.loads(head_df.to_json(orient="records", date_format="iso"))
        col_types = {str(col): str(dtype) for col, dtype in zip(df.columns, df.dtypes)}
        return DatasetPreviewResponse(
            dataset_id=info.dataset_id,
            name=info.name,
            format=info.format,
            columns=[str(c) for c in df.columns],
            column_types=col_types,
            total_rows=int(len(df)),
            rows=records,
        )

    def _update_job(self, job_id: str, **fields: Any) -> None:
        if not fields:
            return
        cols = ", ".join(f"{k} = ?" for k in fields.keys())
        vals = list(fields.values()) + [job_id]
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            conn.execute(f"UPDATE etl_jobs SET {cols} WHERE job_id = ?;", vals)
            conn.execute("COMMIT;")
        finally:
            conn.close()

    def get_job_status(self, job_id: str) -> ETLJobStatusResponse:
        conn = self._connect()
        try:
            row = conn.execute(
                """
                SELECT job_id, job_type, status, current_step, generated_code,
                       python_guard_passed, python_guard_reason, sandbox_status, sandbox_stdout,
                       before_row_count, after_row_count, output_dataset_id, error, created_at, completed_at
                FROM etl_jobs WHERE job_id = ?;
                """,
                (job_id,),
            ).fetchone()
            if not row:
                raise ValueError(f"ETL job '{job_id}' not found.")
            return ETLJobStatusResponse(
                job_id=row[0],
                job_type=row[1],
                status=row[2],
                current_step=row[3],
                generated_code=row[4] or "",
                python_guard_passed=None if row[5] is None else bool(row[5]),
                python_guard_reason=row[6] or "",
                sandbox_status=row[7] or "",
                sandbox_stdout=row[8] or "",
                before_row_count=row[9],
                after_row_count=row[10],
                output_dataset_id=row[11],
                error=row[12],
                created_at=row[13],
                completed_at=row[14],
            )
        finally:
            conn.close()

    def start_extract_job(self, req: ETLExtractRequest, *, actor_id: str) -> str:
        validate_public_http_url(req.url)
        job_id = str(uuid.uuid4())
        now_iso = datetime.now(timezone.utc).isoformat()
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            conn.execute(
                """
                INSERT INTO etl_jobs (job_id, job_type, actor_id, status, current_step, created_at)
                VALUES (?, 'EXTRACT', ?, 'QUEUED', 'Queued for extraction', ?);
                """,
                (job_id, actor_id, now_iso),
            )
            conn.execute("COMMIT;")
        finally:
            conn.close()

        _EXECUTOR.submit(self._run_extract_job, job_id, req, actor_id)
        return job_id

    def _run_extract_job(self, job_id: str, req: ETLExtractRequest, actor_id: str) -> None:
        start = time.perf_counter()
        try:
            self._update_job(job_id, status="RUNNING", current_step="Fetching REST API data")
            job_out_dir = self.extracts_dir / job_id
            job_out_dir.mkdir(parents=True, exist_ok=True)
            etl_tools = ETLTools(workspace=str(self.workspace_root / "jobs"))
            msg = etl_tools.extract_load(
                url=req.url,
                output_folder=str(job_out_dir),
                format=req.output_format,
                output_filename=req.output_filename,
                method=req.method,
                params=req.params or None,
            )
            out_file = job_out_dir / f"{req.output_filename}.{req.output_format}"
            if not out_file.is_file():
                raise RuntimeError(msg)

            self._update_job(job_id, current_step="Registering extracted dataset")
            dataset_id = self._register_dataset(
                name=f"{req.output_filename}.{req.output_format}",
                fmt=req.output_format,
                abs_path=out_file,
                source_type="EXTRACT",
            )
            df = self._read_df(out_file, req.output_format)
            elapsed_ms = round((time.perf_counter() - start) * 1000, 2)
            self._update_job(
                job_id,
                status="COMPLETED",
                current_step="Completed",
                after_row_count=int(len(df)),
                output_dataset_id=dataset_id,
                completed_at=datetime.now(timezone.utc).isoformat(),
            )
            self.history.record(
                execution_id=job_id,
                category="ETL",
                operation_type="EXTRACT",
                actor_id=actor_id,
                user_request=req.url,
                target_name=f"{req.output_filename}.{req.output_format}",
                status="SUCCESS",
                duration_ms=elapsed_ms,
                affected_rows=int(len(df)),
                summary=f"Extracted {len(df)} rows",
            )
        except Exception as exc:
            elapsed_ms = round((time.perf_counter() - start) * 1000, 2)
            self._update_job(
                job_id,
                status="FAILED",
                current_step="Failed",
                error=str(exc),
                completed_at=datetime.now(timezone.utc).isoformat(),
            )
            self.history.record(
                execution_id=job_id,
                category="ETL",
                operation_type="EXTRACT",
                actor_id=actor_id,
                user_request=req.url,
                status="FAILED",
                duration_ms=elapsed_ms,
                summary=str(exc),
            )

    def start_transform_job(self, req: ETLTransformRequest, *, actor_id: str) -> str:
        info, input_path = self.get_dataset_path(req.dataset_id)
        job_id = str(uuid.uuid4())
        now_iso = datetime.now(timezone.utc).isoformat()
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            conn.execute(
                """
                INSERT INTO etl_jobs (job_id, job_type, actor_id, status, current_step, before_row_count, created_at)
                VALUES (?, 'TRANSFORM', ?, 'QUEUED', 'Queued for transformation', ?, ?);
                """,
                (job_id, actor_id, info.row_count, now_iso),
            )
            conn.execute("COMMIT;")
        finally:
            conn.close()

        _EXECUTOR.submit(self._run_transform_job, job_id, req, info, input_path, actor_id)
        return job_id

    def _run_transform_job(
        self,
        job_id: str,
        req: ETLTransformRequest,
        info: DatasetInfo,
        input_path: Path,
        actor_id: str,
    ) -> None:
        start = time.perf_counter()
        try:
            etl_tools = ETLTools(workspace=str(self.workspace_root / "jobs"))
            self._update_job(job_id, status="RUNNING", current_step="Generating Pandas transformation code")
            context_preview = etl_tools.transform_load_context(str(input_path))
            output_filename = f"{req.output_filename}.{req.output_format}"

            prompt = f"""
You are a Python Data Analyst creating secure Pandas transformation code.
Write ONLY executable Python code with no markdown fences, no explanations, and no comments.

ENVIRONMENT CONVENTIONS:
- Input directory is `INPUT_DIR` (Path).
- Output directory is `OUTPUT_DIR` (Path).
- Read input from: `INPUT_DIR / "{input_path.name}"`
- Write output to: `OUTPUT_DIR / "{output_filename}"`
- Use standard pandas methods (`pd.read_csv`, `pd.read_json`, `pd.read_parquet`, `df.to_csv(..., index=False)`, `df.to_json(..., orient='records', indent=2)`, `df.to_parquet(..., index=False)`).
- Do NOT import os, sys, subprocess, socket, pathlib, or requests.

TRANSFORMATION REQUIREMENT:
{req.prompt}

DATASET PREVIEW & SCHEMA:
{context_preview}
""".strip()

            raw_code = pick_llm("low").invoke(prompt)
            text = raw_code.content if hasattr(raw_code, "content") else str(raw_code)
            pandas_code = text.strip()
            if pandas_code.startswith("```"):
                lines = pandas_code.splitlines()
                if len(lines) >= 2:
                    pandas_code = "\n".join(lines[1:-1] if lines[-1].strip() == "```" else lines[1:]).strip()

            self._update_job(
                job_id,
                current_step="Validating Python AST (PythonGuard)",
                generated_code=pandas_code,
            )
            guard_res = PythonGuard().validate(pandas_code)
            if not guard_res.is_safe:
                self._update_job(
                    job_id,
                    status="FAILED",
                    current_step="Rejected by PythonGuard",
                    python_guard_passed=0,
                    python_guard_reason=guard_res.reason,
                    error=guard_res.reason,
                    completed_at=datetime.now(timezone.utc).isoformat(),
                )
                return

            self._update_job(
                job_id,
                python_guard_passed=1,
                python_guard_reason=guard_res.reason,
                current_step="Executing in isolated Docker sandbox",
            )
            job_out_dir = self.outputs_dir / job_id
            job_out_dir.mkdir(parents=True, exist_ok=True)
            sandbox_res = etl_tools.sandbox_service.execute_pandas_code(
                generated_code=pandas_code,
                input_file=str(input_path),
                output_folder=str(job_out_dir),
            )
            out_file = job_out_dir / output_filename
            if not out_file.is_file():
                raise RuntimeError("Sandbox finished without creating the expected output file.")

            dataset_id = self._register_dataset(
                name=output_filename,
                fmt=req.output_format,
                abs_path=out_file,
                source_type="TRANSFORM",
            )
            out_df = self._read_df(out_file, req.output_format)
            elapsed_ms = round((time.perf_counter() - start) * 1000, 2)
            self._update_job(
                job_id,
                status="COMPLETED",
                current_step="Completed",
                sandbox_status=sandbox_res.get("status", "success"),
                sandbox_stdout=sandbox_res.get("stdout", ""),
                after_row_count=int(len(out_df)),
                output_dataset_id=dataset_id,
                completed_at=datetime.now(timezone.utc).isoformat(),
            )
            self.history.record(
                execution_id=job_id,
                category="ETL",
                operation_type="TRANSFORM",
                actor_id=actor_id,
                user_request=req.prompt,
                target_name=output_filename,
                status="SUCCESS",
                duration_ms=elapsed_ms,
                affected_rows=int(len(out_df)),
                summary=f"Transformed {info.row_count} -> {len(out_df)} rows",
            )
        except Exception as exc:
            elapsed_ms = round((time.perf_counter() - start) * 1000, 2)
            self._update_job(
                job_id,
                status="FAILED",
                current_step="Failed",
                sandbox_status="failed",
                error=str(exc),
                completed_at=datetime.now(timezone.utc).isoformat(),
            )
            self.history.record(
                execution_id=job_id,
                category="ETL",
                operation_type="TRANSFORM",
                actor_id=actor_id,
                user_request=req.prompt,
                target_name=info.name,
                status="FAILED",
                duration_ms=elapsed_ms,
                summary=str(exc),
            )

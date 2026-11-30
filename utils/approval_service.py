from __future__ import annotations

import hashlib
import hmac
import json
import os
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from models.approval_schema import ApprovalRecord, ApprovalStateEvent, ApprovalStatus
from models.operation_schema import DatabaseOperationPlan, ImpactAnalysisResult
from utils.audit_logger import AuditLogger
from utils.canonical import canonical_json, canonical_sha256, derive_advisory_lock_keys
from utils.database import get_reconciler_connection


SCHEMA_POLICY_VERSION = "2026-11-v1"

LEGAL_TRANSITIONS: dict[Optional[str], set[str]] = {
    None: {"PENDING"},
    "PENDING": {"APPROVED", "REJECTED", "EXPIRED"},
    "APPROVED": {"EXECUTING", "EXPIRED"},
    "EXECUTING": {"EXECUTED", "FAILED", "UNKNOWN"},
    "UNKNOWN": {"EXECUTED", "FAILED"},
}


class IntegrityViolationError(PermissionError):
    """Raised when plan hash, decision MAC, or transition chain integrity fails."""


class SelfApprovalForbiddenError(PermissionError):
    """Raised when four-eyes policy prohibits self-approval."""


class ClaimInvalidatedError(PermissionError):
    """Raised when an execution claim is invalidated or already settled."""


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _get_approval_hmac_secret() -> str:
    secret = os.getenv("APPROVAL_HMAC_SECRET", "")
    if secret:
        return secret
    # Deterministic dev fallback only when explicitly running without production enforcement
    if os.getenv("ENFORCE_FOUR_EYES", "false").lower() == "true":
        raise RuntimeError("APPROVAL_HMAC_SECRET must be set when ENFORCE_FOUR_EYES=true.")
    return "dev-local-approval-hmac-secret-change-me"


def _get_receipt_hmac_secret() -> str:
    secret = os.getenv("RECEIPT_HMAC_SECRET", "")
    if secret:
        return secret
    if os.getenv("ENFORCE_FOUR_EYES", "false").lower() == "true":
        raise RuntimeError("RECEIPT_HMAC_SECRET must be set when ENFORCE_FOUR_EYES=true.")
    return "dev-local-receipt-hmac-secret-change-me"


def compute_receipt_mac(
    *,
    idempotency_key: str,
    approval_id: str,
    operation_id: str,
    plan_hash: str,
    operation_type: str,
    target_table: str,
    execution_outcome: str,
    affected_rows: int,
    secret: Optional[str] = None,
) -> str:
    payload = (
        f"{idempotency_key}|{approval_id}|{operation_id}|{plan_hash}|"
        f"{operation_type}|{target_table}|{execution_outcome}|{affected_rows}"
    )
    key = (secret or _get_receipt_hmac_secret()).encode("utf-8")
    return hmac.new(key, payload.encode("utf-8"), hashlib.sha256).hexdigest()


def calculate_plan_hash(
    plan: DatabaseOperationPlan,
    *,
    normalized_sql: str,
    snapshot_fingerprint: str,
    approved_max_rows: int,
    requested_by: str,
    schema_policy_version: str = SCHEMA_POLICY_VERSION,
) -> str:
    """
    Canonical SHA-256 over all 8 execution-defining fields:
    schema_policy_version, operation_type, target_table, normalized_sql,
    parameters, snapshot_fingerprint, approved_max_rows, requested_by.
    """
    payload = {
        "schema_policy_version": schema_policy_version,
        "operation_type": plan.operation_type,
        "target_table": plan.target_table.lower(),
        "normalized_sql": normalized_sql,
        "parameters": plan.parameters,
        "snapshot_fingerprint": snapshot_fingerprint,
        "approved_max_rows": int(approved_max_rows),
        "requested_by": requested_by,
    }
    return canonical_sha256(payload)


def compute_approval_decision_mac(
    *,
    approval_id: str,
    plan_hash: str,
    requested_by: str,
    approver_id: str,
    decision: str,
    decided_at: datetime,
    expires_at: datetime,
    approved_max_rows: int,
    secret: Optional[str] = None,
) -> str:
    payload = {
        "approval_id": approval_id,
        "plan_hash": plan_hash,
        "requested_by": requested_by,
        "approver_id": approver_id,
        "decision": decision,
        "decided_at": decided_at.astimezone(timezone.utc).isoformat(),
        "expires_at": expires_at.astimezone(timezone.utc).isoformat(),
        "approved_max_rows": int(approved_max_rows),
    }
    key = (secret or _get_approval_hmac_secret()).encode("utf-8")
    return hmac.new(key, canonical_json(payload).encode("utf-8"), hashlib.sha256).hexdigest()


def compute_transition_event_mac(
    *,
    approval_id: str,
    seq: int,
    previous_status: Optional[str],
    new_status: str,
    plan_hash: str,
    idempotency_key: Optional[str],
    event_timestamp: datetime,
    previous_event_mac: str,
    secret: Optional[str] = None,
) -> str:
    payload = {
        "approval_id": approval_id,
        "seq": int(seq),
        "previous_status": previous_status,
        "new_status": new_status,
        "plan_hash": plan_hash,
        "idempotency_key": idempotency_key,
        "event_timestamp": event_timestamp.astimezone(timezone.utc).isoformat(),
        "previous_event_mac": previous_event_mac,
    }
    key = (secret or _get_approval_hmac_secret()).encode("utf-8")
    return hmac.new(key, canonical_json(payload).encode("utf-8"), hashlib.sha256).hexdigest()


class ApprovalService:
    """
    Backend-persisted HITL approval store with:
    - 8-field typed canonical plan hashing
    - Approval-decision HMAC binding
    - Authoritative append-only HMAC-chained state-transition log
    - Production four-eyes enforcement
    - Atomic APPROVED -> EXECUTING lease claiming
    - Non-autocommit advisory-lock-fenced PostgreSQL receipt reconciliation
    """

    def __init__(
        self,
        db_path: str | Path = "data/governance.db",
        approval_hmac_secret: Optional[str] = None,
        receipt_hmac_secret: Optional[str] = None,
        audit_logger: Optional[AuditLogger] = None,
    ):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._approval_secret = approval_hmac_secret
        self._receipt_secret = receipt_hmac_secret
        self.audit_logger = audit_logger or AuditLogger(self.db_path)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=5.0, isolation_level=None)
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    def _init_schema(self) -> None:
        conn = self._connect()
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS approval_requests (
                    approval_id           TEXT PRIMARY KEY,
                    operation_id          TEXT NOT NULL,
                    thread_id             TEXT NOT NULL,
                    schema_policy_version TEXT NOT NULL,
                    operation_type        TEXT NOT NULL,
                    target_table          TEXT NOT NULL,
                    normalized_sql        TEXT NOT NULL,
                    parameters_json       TEXT NOT NULL,
                    plan_hash             TEXT NOT NULL,
                    snapshot_fingerprint  TEXT NOT NULL,
                    approved_max_rows     INTEGER NOT NULL,
                    risk_level            TEXT NOT NULL,
                    requested_by          TEXT NOT NULL,
                    approver_id           TEXT,
                    decision              TEXT,
                    approval_decision_mac TEXT,
                    auth_mode             TEXT NOT NULL,
                    status                TEXT NOT NULL,
                    created_at            TEXT NOT NULL,
                    expires_at            TEXT NOT NULL,
                    decided_at            TEXT,
                    used_at               TEXT,
                    idempotency_key       TEXT,
                    lease_expires_at      TEXT,
                    pg_txid               INTEGER,
                    affected_rows         INTEGER,
                    rejection_reason      TEXT NOT NULL DEFAULT '',
                    error_details         TEXT NOT NULL DEFAULT ''
                );
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS approval_state_events (
                    approval_id        TEXT NOT NULL REFERENCES approval_requests(approval_id),
                    seq                INTEGER NOT NULL,
                    previous_status    TEXT,
                    new_status         TEXT NOT NULL,
                    plan_hash          TEXT NOT NULL,
                    idempotency_key    TEXT,
                    event_timestamp    TEXT NOT NULL,
                    previous_event_mac TEXT NOT NULL,
                    event_mac          TEXT NOT NULL,
                    PRIMARY KEY (approval_id, seq)
                );
                """
            )
        finally:
            conn.close()

    def _row_to_record(self, row: tuple) -> ApprovalRecord:
        return ApprovalRecord(
            approval_id=row[0],
            operation_id=row[1],
            thread_id=row[2],
            schema_policy_version=row[3],
            operation_type=row[4],
            target_table=row[5],
            normalized_sql=row[6],
            parameters=json.loads(row[7] or "{}"),
            plan_hash=row[8],
            snapshot_fingerprint=row[9],
            approved_max_rows=row[10],
            risk_level=row[11],
            requested_by=row[12],
            approver_id=row[13],
            decision=row[14],
            approval_decision_mac=row[15],
            auth_mode=row[16],
            status=row[17],
            created_at=datetime.fromisoformat(row[18]),
            expires_at=datetime.fromisoformat(row[19]),
            decided_at=datetime.fromisoformat(row[20]) if row[20] else None,
            used_at=datetime.fromisoformat(row[21]) if row[21] else None,
            idempotency_key=row[22],
            lease_expires_at=datetime.fromisoformat(row[23]) if row[23] else None,
            pg_txid=row[24],
            affected_rows=row[25],
            rejection_reason=row[26] or "",
            error_details=row[27] or "",
        )

    def _fetch_record(self, conn: sqlite3.Connection, approval_id: str) -> ApprovalRecord:
        cur = conn.execute(
            """
            SELECT approval_id, operation_id, thread_id, schema_policy_version,
                   operation_type, target_table, normalized_sql, parameters_json,
                   plan_hash, snapshot_fingerprint, approved_max_rows, risk_level,
                   requested_by, approver_id, decision, approval_decision_mac,
                   auth_mode, status, created_at, expires_at, decided_at, used_at,
                   idempotency_key, lease_expires_at, pg_txid, affected_rows,
                   rejection_reason, error_details
            FROM approval_requests
            WHERE approval_id = ?;
            """,
            (approval_id,),
        )
        row = cur.fetchone()
        if row is None:
            raise PermissionError(f"Approval record '{approval_id}' does not exist.")
        return self._row_to_record(row)

    def verify_transition_chain(
        self,
        conn: sqlite3.Connection,
        approval_id: str,
        record: Optional[ApprovalRecord] = None,
    ) -> list[ApprovalStateEvent]:
        """
        Verify the append-only HMAC-chained state-transition log is intact,
        follows legal state-machine transitions, and matches approval_requests.
        """
        rec = record or self._fetch_record(conn, approval_id)
        cur = conn.execute(
            """
            SELECT approval_id, seq, previous_status, new_status, plan_hash,
                   idempotency_key, event_timestamp, previous_event_mac, event_mac
            FROM approval_state_events
            WHERE approval_id = ?
            ORDER BY seq ASC;
            """,
            (approval_id,),
        )
        rows = cur.fetchall()
        if not rows:
            raise IntegrityViolationError(f"Missing transition event chain for '{approval_id}'.")

        events: list[ApprovalStateEvent] = []
        expected_prev_status: Optional[str] = None
        expected_prev_mac = ""
        for idx, r in enumerate(rows, start=1):
            ev = ApprovalStateEvent(
                approval_id=r[0],
                seq=r[1],
                previous_status=r[2],
                new_status=r[3],
                plan_hash=r[4],
                idempotency_key=r[5],
                event_timestamp=datetime.fromisoformat(r[6]),
                previous_event_mac=r[7],
                event_mac=r[8],
            )
            if ev.seq != idx:
                raise IntegrityViolationError(f"Non-sequential transition event seq={ev.seq} for '{approval_id}'.")
            if ev.previous_status != expected_prev_status:
                raise IntegrityViolationError(
                    f"Broken previous_status in chain for '{approval_id}': {ev.previous_status} != {expected_prev_status}."
                )
            if ev.new_status not in LEGAL_TRANSITIONS.get(ev.previous_status, set()):
                raise IntegrityViolationError(
                    f"Illegal transition {ev.previous_status} -> {ev.new_status} for '{approval_id}'."
                )
            if ev.previous_event_mac != expected_prev_mac:
                raise IntegrityViolationError(f"Broken previous_event_mac linkage for '{approval_id}'.")
            if ev.plan_hash != rec.plan_hash:
                raise IntegrityViolationError(f"Plan hash mismatch in transition chain for '{approval_id}'.")

            expected_mac = compute_transition_event_mac(
                approval_id=ev.approval_id,
                seq=ev.seq,
                previous_status=ev.previous_status,
                new_status=ev.new_status,
                plan_hash=ev.plan_hash,
                idempotency_key=ev.idempotency_key,
                event_timestamp=ev.event_timestamp,
                previous_event_mac=ev.previous_event_mac,
                secret=self._approval_secret,
            )
            if not hmac.compare_digest(ev.event_mac, expected_mac):
                raise IntegrityViolationError(f"Tampered transition event MAC at seq={ev.seq} for '{approval_id}'.")

            expected_prev_status = ev.new_status
            expected_prev_mac = ev.event_mac
            events.append(ev)

        head = events[-1]
        if head.new_status != rec.status:
            raise IntegrityViolationError(
                f"Mutable approval_requests.status ('{rec.status}') disagrees with "
                f"authoritative event chain head ('{head.new_status}')."
            )
        if head.idempotency_key != rec.idempotency_key:
            raise IntegrityViolationError(
                f"idempotency_key mismatch between approval_requests and event chain head for '{approval_id}'."
            )
        return events

    def _append_transition_event(
        self,
        conn: sqlite3.Connection,
        *,
        approval_id: str,
        previous_status: Optional[str],
        new_status: ApprovalStatus,
        plan_hash: str,
        idempotency_key: Optional[str],
        event_timestamp: datetime,
        prev_events: list[ApprovalStateEvent],
    ) -> ApprovalStateEvent:
        seq = len(prev_events) + 1
        prev_mac = prev_events[-1].event_mac if prev_events else ""
        if new_status not in LEGAL_TRANSITIONS.get(previous_status, set()):
            raise IntegrityViolationError(f"Illegal state transition {previous_status} -> {new_status}")
        ev_mac = compute_transition_event_mac(
            approval_id=approval_id,
            seq=seq,
            previous_status=previous_status,
            new_status=new_status,
            plan_hash=plan_hash,
            idempotency_key=idempotency_key,
            event_timestamp=event_timestamp,
            previous_event_mac=prev_mac,
            secret=self._approval_secret,
        )
        conn.execute(
            """
            INSERT INTO approval_state_events (
                approval_id, seq, previous_status, new_status, plan_hash,
                idempotency_key, event_timestamp, previous_event_mac, event_mac
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                approval_id,
                seq,
                previous_status,
                new_status,
                plan_hash,
                idempotency_key,
                event_timestamp.astimezone(timezone.utc).isoformat(),
                prev_mac,
                ev_mac,
            ),
        )
        return ApprovalStateEvent(
            approval_id=approval_id,
            seq=seq,
            previous_status=previous_status,
            new_status=new_status,
            plan_hash=plan_hash,
            idempotency_key=idempotency_key,
            event_timestamp=event_timestamp,
            previous_event_mac=prev_mac,
            event_mac=ev_mac,
        )

    def create_approval_request(
        self,
        *,
        plan: DatabaseOperationPlan,
        normalized_sql: str,
        impact: ImpactAnalysisResult,
        operation_id: str,
        thread_id: str,
        requested_by: str,
        auth_mode: str = "demo_unauthenticated",
        ttl_seconds: Optional[int] = None,
    ) -> ApprovalRecord:
        if not requested_by or requested_by.strip().lower() == "anonymous":
            raise PermissionError("A non-anonymous requester identity is required.")
        if impact.blocked_reasons or impact.exceeds_row_limit:
            raise PermissionError(f"Operation is blocked by policy: {'; '.join(impact.blocked_reasons)}")

        approved_max_rows = min(max(1, impact.affected_row_count), impact.max_allowed_rows)
        plan_hash = calculate_plan_hash(
            plan,
            normalized_sql=normalized_sql,
            snapshot_fingerprint=impact.snapshot_fingerprint,
            approved_max_rows=approved_max_rows,
            requested_by=requested_by,
        )

        ttl = ttl_seconds or int(os.getenv("APPROVAL_TTL_SECONDS", "600"))
        now = _utc_now()
        expires_at = now + timedelta(seconds=ttl)
        approval_id = str(uuid.uuid4())

        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            conn.execute(
                """
                INSERT INTO approval_requests (
                    approval_id, operation_id, thread_id, schema_policy_version,
                    operation_type, target_table, normalized_sql, parameters_json,
                    plan_hash, snapshot_fingerprint, approved_max_rows, risk_level,
                    requested_by, auth_mode, status, created_at, expires_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING', ?, ?);
                """,
                (
                    approval_id,
                    operation_id,
                    thread_id,
                    SCHEMA_POLICY_VERSION,
                    plan.operation_type,
                    plan.target_table.lower(),
                    normalized_sql,
                    json.dumps(plan.parameters, sort_keys=True, default=str),
                    plan_hash,
                    impact.snapshot_fingerprint,
                    approved_max_rows,
                    impact.risk_level,
                    requested_by,
                    auth_mode,
                    now.isoformat(),
                    expires_at.isoformat(),
                ),
            )
            self._append_transition_event(
                conn,
                approval_id=approval_id,
                previous_status=None,
                new_status="PENDING",
                plan_hash=plan_hash,
                idempotency_key=None,
                event_timestamp=now,
                prev_events=[],
            )
            conn.execute("COMMIT;")
            return self.get_approval(approval_id)
        except Exception:
            conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    def get_approval(self, approval_id: str) -> ApprovalRecord:
        conn = self._connect()
        try:
            rec = self._fetch_record(conn, approval_id)
            self.verify_transition_chain(conn, approval_id, rec)
            return rec
        finally:
            conn.close()

    def list_approvals(
        self,
        *,
        status: Optional[str] = None,
        limit: int = 50,
    ) -> list[ApprovalRecord]:
        """List approval records optionally filtered by status, newest first."""
        safe_limit = max(1, min(int(limit), 200))
        conn = self._connect()
        try:
            if status:
                cur = conn.execute(
                    """
                    SELECT approval_id, operation_id, thread_id, schema_policy_version,
                           operation_type, target_table, normalized_sql, parameters_json,
                           plan_hash, snapshot_fingerprint, approved_max_rows, risk_level,
                           requested_by, approver_id, decision, approval_decision_mac,
                           auth_mode, status, created_at, expires_at, decided_at, used_at,
                           idempotency_key, lease_expires_at, pg_txid, affected_rows,
                           rejection_reason, error_details
                    FROM approval_requests
                    WHERE status = ?
                    ORDER BY created_at DESC
                    LIMIT ?;
                    """,
                    (status, safe_limit),
                )
            else:
                cur = conn.execute(
                    """
                    SELECT approval_id, operation_id, thread_id, schema_policy_version,
                           operation_type, target_table, normalized_sql, parameters_json,
                           plan_hash, snapshot_fingerprint, approved_max_rows, risk_level,
                           requested_by, approver_id, decision, approval_decision_mac,
                           auth_mode, status, created_at, expires_at, decided_at, used_at,
                           idempotency_key, lease_expires_at, pg_txid, affected_rows,
                           rejection_reason, error_details
                    FROM approval_requests
                    ORDER BY created_at DESC
                    LIMIT ?;
                    """,
                    (safe_limit,),
                )
            return [self._row_to_record(row) for row in cur.fetchall()]
        finally:
            conn.close()

    def _validate_actor_authorization(
        self,
        *,
        record: ApprovalRecord,
        actor_id: str,
        actor_roles: Optional[list[str]],
    ) -> None:
        if not actor_id or actor_id.strip().lower() == "anonymous":
            raise PermissionError("Anonymous approval/rejection is forbidden.")
        enforce_four_eyes = os.getenv("ENFORCE_FOUR_EYES", "false").lower() == "true"
        if enforce_four_eyes and (
            record.operation_type == "DELETE" or record.risk_level in ("HIGH", "CRITICAL")
        ):
            if actor_id == record.requested_by:
                raise SelfApprovalForbiddenError(
                    "Four-eyes policy forbids self-approval on DELETE or HIGH/CRITICAL operations."
                )
            roles = set(actor_roles or [])
            if not (roles & {"db_approver", "db_admin"}):
                raise PermissionError(
                    "Actor lacks 'db_approver' or 'db_admin' role required for high-risk/DELETE approval."
                )

    def approve_request(
        self,
        approval_id: str,
        actor_id: str,
        *,
        actor_roles: Optional[list[str]] = None,
        auth_mode: str = "demo_unauthenticated",
    ) -> ApprovalRecord:
        now = _utc_now()
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            rec = self._fetch_record(conn, approval_id)
            events = self.verify_transition_chain(conn, approval_id, rec)
            if rec.status != "PENDING":
                raise PermissionError(f"Cannot approve request in status '{rec.status}'.")
            if now >= rec.expires_at:
                self._append_transition_event(
                    conn,
                    approval_id=approval_id,
                    previous_status="PENDING",
                    new_status="EXPIRED",
                    plan_hash=rec.plan_hash,
                    idempotency_key=None,
                    event_timestamp=now,
                    prev_events=events,
                )
                conn.execute("UPDATE approval_requests SET status = 'EXPIRED' WHERE approval_id = ?;", (approval_id,))
                conn.execute("COMMIT;")
                raise PermissionError("Approval request has expired.")

            self._validate_actor_authorization(record=rec, actor_id=actor_id, actor_roles=actor_roles)

            decision_mac = compute_approval_decision_mac(
                approval_id=rec.approval_id,
                plan_hash=rec.plan_hash,
                requested_by=rec.requested_by,
                approver_id=actor_id,
                decision="APPROVE",
                decided_at=now,
                expires_at=rec.expires_at,
                approved_max_rows=rec.approved_max_rows,
                secret=self._approval_secret,
            )

            self._append_transition_event(
                conn,
                approval_id=approval_id,
                previous_status="PENDING",
                new_status="APPROVED",
                plan_hash=rec.plan_hash,
                idempotency_key=None,
                event_timestamp=now,
                prev_events=events,
            )
            conn.execute(
                """
                UPDATE approval_requests
                SET status = 'APPROVED',
                    approver_id = ?,
                    decision = 'APPROVE',
                    approval_decision_mac = ?,
                    auth_mode = ?,
                    decided_at = ?
                WHERE approval_id = ? AND status = 'PENDING';
                """,
                (actor_id, decision_mac, auth_mode, now.isoformat(), approval_id),
            )
            conn.execute("COMMIT;")
            return self.get_approval(approval_id)
        except PermissionError:
            raise
        except Exception:
            conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    def reject_request(
        self,
        approval_id: str,
        actor_id: str,
        reason: str = "Rejected by operator.",
        *,
        auth_mode: str = "demo_unauthenticated",
    ) -> ApprovalRecord:
        if not actor_id or actor_id.strip().lower() == "anonymous":
            raise PermissionError("Anonymous rejection is forbidden.")
        now = _utc_now()
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            rec = self._fetch_record(conn, approval_id)
            events = self.verify_transition_chain(conn, approval_id, rec)
            if rec.status != "PENDING":
                raise PermissionError(f"Cannot reject request in status '{rec.status}'.")

            decision_mac = compute_approval_decision_mac(
                approval_id=rec.approval_id,
                plan_hash=rec.plan_hash,
                requested_by=rec.requested_by,
                approver_id=actor_id,
                decision="REJECT",
                decided_at=now,
                expires_at=rec.expires_at,
                approved_max_rows=rec.approved_max_rows,
                secret=self._approval_secret,
            )
            self._append_transition_event(
                conn,
                approval_id=approval_id,
                previous_status="PENDING",
                new_status="REJECTED",
                plan_hash=rec.plan_hash,
                idempotency_key=None,
                event_timestamp=now,
                prev_events=events,
            )
            conn.execute(
                """
                UPDATE approval_requests
                SET status = 'REJECTED',
                    approver_id = ?,
                    decision = 'REJECT',
                    approval_decision_mac = ?,
                    auth_mode = ?,
                    decided_at = ?,
                    rejection_reason = ?
                WHERE approval_id = ? AND status = 'PENDING';
                """,
                (actor_id, decision_mac, auth_mode, now.isoformat(), reason, approval_id),
            )
            conn.execute("COMMIT;")
            return self.get_approval(approval_id)
        except Exception:
            conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    def _verify_decision_mac(self, rec: ApprovalRecord) -> None:
        if rec.decision != "APPROVE":
            raise PermissionError(f"Execution blocked: decision is '{rec.decision}', must be 'APPROVE'.")
        if not rec.approver_id or not rec.decided_at or not rec.approval_decision_mac:
            raise IntegrityViolationError("Approval record is missing decision signature metadata.")
        expected = compute_approval_decision_mac(
            approval_id=rec.approval_id,
            plan_hash=rec.plan_hash,
            requested_by=rec.requested_by,
            approver_id=rec.approver_id,
            decision=rec.decision,
            decided_at=rec.decided_at,
            expires_at=rec.expires_at,
            approved_max_rows=rec.approved_max_rows,
            secret=self._approval_secret,
        )
        if not hmac.compare_digest(rec.approval_decision_mac, expected):
            raise IntegrityViolationError("Approval decision HMAC verification failed.")

    def claim_execution(
        self,
        *,
        approval_id: str,
        plan: DatabaseOperationPlan,
        normalized_sql: str,
        snapshot_fingerprint: str,
        expected_plan_hash: str,
        executing_actor_id: str,
        lease_seconds: Optional[int] = None,
    ) -> ApprovalRecord:
        """
        Atomically transition APPROVED -> EXECUTING after verifying:
        - authoritative event chain integrity & head == APPROVED
        - zero prior execution attempts
        - decision == APPROVE & valid approval_decision_mac
        - recomputed 8-field plan_hash == record.plan_hash == expected_plan_hash
        - unexpired approval
        """
        lease_ttl = lease_seconds or int(os.getenv("EXECUTION_LEASE_SECONDS", "45"))
        now = _utc_now()
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            rec = self._fetch_record(conn, approval_id)
            events = self.verify_transition_chain(conn, approval_id, rec)

            if rec.status != "APPROVED":
                raise ClaimInvalidatedError(f"Approval '{approval_id}' is in status '{rec.status}', cannot claim.")
            if any(ev.new_status in ("EXECUTING", "EXECUTED", "FAILED", "UNKNOWN") for ev in events):
                raise IntegrityViolationError(f"Approval '{approval_id}' has prior execution history.")

            self._verify_decision_mac(rec)

            recomputed_hash = calculate_plan_hash(
                plan,
                normalized_sql=normalized_sql,
                snapshot_fingerprint=snapshot_fingerprint,
                approved_max_rows=rec.approved_max_rows,
                requested_by=rec.requested_by,
                schema_policy_version=rec.schema_policy_version,
            )
            if recomputed_hash != expected_plan_hash or recomputed_hash != rec.plan_hash:
                raise IntegrityViolationError("Plan hash mismatch: execution plan or snapshot has changed.")

            if os.getenv("ENFORCE_FOUR_EYES", "false").lower() == "true":
                if rec.approver_id == rec.requested_by and (
                    rec.operation_type == "DELETE" or rec.risk_level in ("HIGH", "CRITICAL")
                ):
                    raise SelfApprovalForbiddenError("Four-eyes violation detected at execution claim.")
                if executing_actor_id and executing_actor_id != rec.requested_by and executing_actor_id != rec.approver_id:
                    raise PermissionError("Executing actor is not authorized for this approval.")

            if now >= rec.expires_at:
                self._append_transition_event(
                    conn,
                    approval_id=approval_id,
                    previous_status="APPROVED",
                    new_status="EXPIRED",
                    plan_hash=rec.plan_hash,
                    idempotency_key=None,
                    event_timestamp=now,
                    prev_events=events,
                )
                conn.execute("UPDATE approval_requests SET status = 'EXPIRED' WHERE approval_id = ?;", (approval_id,))
                conn.execute("COMMIT;")
                raise PermissionError("Approval has expired before execution.")

            idempotency_key = str(uuid.uuid4())
            lease_expires_at = now + timedelta(seconds=lease_ttl)

            self._append_transition_event(
                conn,
                approval_id=approval_id,
                previous_status="APPROVED",
                new_status="EXECUTING",
                plan_hash=rec.plan_hash,
                idempotency_key=idempotency_key,
                event_timestamp=now,
                prev_events=events,
            )
            cur = conn.execute(
                """
                UPDATE approval_requests
                SET status = 'EXECUTING',
                    idempotency_key = ?,
                    lease_expires_at = ?,
                    used_at = ?
                WHERE approval_id = ?
                  AND status = 'APPROVED'
                  AND used_at IS NULL
                  AND plan_hash = ?
                  AND expires_at > ?;
                """,
                (
                    idempotency_key,
                    lease_expires_at.isoformat(),
                    now.isoformat(),
                    approval_id,
                    rec.plan_hash,
                    now.isoformat(),
                ),
            )
            if cur.rowcount != 1:
                conn.execute("ROLLBACK;")
                raise ClaimInvalidatedError("Concurrent claim race lost.")
            conn.execute("COMMIT;")
            return self.get_approval(approval_id)
        except PermissionError:
            raise
        except Exception:
            conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    def verify_executing_claim(
        self,
        *,
        approval_id: str,
        idempotency_key: str,
        expected_plan_hash: str,
    ) -> ApprovalRecord:
        """
        Called immediately AFTER acquiring PostgreSQL pg_advisory_xact_lock.
        Aborts if reconciler already settled FAILED/UNKNOWN or lease expired.
        """
        now = _utc_now()
        conn = self._connect()
        try:
            rec = self._fetch_record(conn, approval_id)
            self.verify_transition_chain(conn, approval_id, rec)
            if rec.status != "EXECUTING":
                raise ClaimInvalidatedError(
                    f"Execution claim invalidated while waiting for PG lock (current status='{rec.status}')."
                )
            if rec.idempotency_key != idempotency_key or rec.plan_hash != expected_plan_hash:
                raise IntegrityViolationError("Execution claim idempotency_key or plan_hash mismatch.")
            if rec.lease_expires_at is None or now >= rec.lease_expires_at:
                raise ClaimInvalidatedError("Execution lease expired before DML could begin.")
            return rec
        finally:
            conn.close()

    def complete_execution_idempotent(
        self,
        *,
        approval_id: str,
        idempotency_key: str,
        expected_plan_hash: str,
        affected_rows: int,
        pg_txid: Optional[int] = None,
    ) -> ApprovalRecord:
        """
        Idempotent post-commit update:
        - EXECUTING or UNKNOWN with matching idempotency_key -> EXECUTED
        - Already EXECUTED with matching idempotency_key & plan_hash -> idempotent success
        - FAILED/REJECTED/EXPIRED or mismatched idempotency_key -> IntegrityViolationError
        """
        now = _utc_now()
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            rec = self._fetch_record(conn, approval_id)
            events = self.verify_transition_chain(conn, approval_id, rec)

            if rec.idempotency_key != idempotency_key or rec.plan_hash != expected_plan_hash:
                raise IntegrityViolationError(
                    f"Post-commit integrity violation: idempotency_key/plan_hash mismatch for '{approval_id}'."
                )

            if rec.status == "EXECUTED":
                conn.execute("COMMIT;")
                return rec

            if rec.status in ("EXECUTING", "UNKNOWN"):
                self._append_transition_event(
                    conn,
                    approval_id=approval_id,
                    previous_status=rec.status,
                    new_status="EXECUTED",
                    plan_hash=rec.plan_hash,
                    idempotency_key=idempotency_key,
                    event_timestamp=now,
                    prev_events=events,
                )
                conn.execute(
                    """
                    UPDATE approval_requests
                    SET status = 'EXECUTED',
                        affected_rows = ?,
                        pg_txid = COALESCE(?, pg_txid)
                    WHERE approval_id = ? AND idempotency_key = ? AND status IN ('EXECUTING', 'UNKNOWN');
                    """,
                    (affected_rows, pg_txid, approval_id, idempotency_key),
                )
                conn.execute("COMMIT;")
                return self.get_approval(approval_id)

            raise IntegrityViolationError(
                f"Post-commit integrity violation: unexpected status '{rec.status}' after PG commit."
            )
        except Exception:
            conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    def fail_execution_idempotent(
        self,
        *,
        approval_id: str,
        idempotency_key: str,
        expected_plan_hash: str,
        error_details: str,
    ) -> ApprovalRecord:
        """Idempotent post-rollback update (handles race where reconciler already settled FAILED)."""
        now = _utc_now()
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            rec = self._fetch_record(conn, approval_id)
            events = self.verify_transition_chain(conn, approval_id, rec)

            if rec.idempotency_key != idempotency_key or rec.plan_hash != expected_plan_hash:
                raise IntegrityViolationError("Post-rollback integrity violation: idempotency/plan mismatch.")

            if rec.status == "FAILED":
                conn.execute("COMMIT;")
                return rec

            if rec.status in ("EXECUTING", "UNKNOWN"):
                self._append_transition_event(
                    conn,
                    approval_id=approval_id,
                    previous_status=rec.status,
                    new_status="FAILED",
                    plan_hash=rec.plan_hash,
                    idempotency_key=idempotency_key,
                    event_timestamp=now,
                    prev_events=events,
                )
                conn.execute(
                    """
                    UPDATE approval_requests
                    SET status = 'FAILED', error_details = ?
                    WHERE approval_id = ? AND idempotency_key = ? AND status IN ('EXECUTING', 'UNKNOWN');
                    """,
                    (error_details, approval_id, idempotency_key),
                )
                conn.execute("COMMIT;")
                return self.get_approval(approval_id)

            raise IntegrityViolationError(f"Unexpected status '{rec.status}' after rollback.")
        except Exception:
            conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    def mark_unknown_execution(
        self,
        *,
        approval_id: str,
        idempotency_key: str,
        expected_plan_hash: str,
        error_details: str,
    ) -> ApprovalRecord:
        """Transition EXECUTING -> UNKNOWN on ambiguous commit or unreachable reconciliation."""
        now = _utc_now()
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            rec = self._fetch_record(conn, approval_id)
            events = self.verify_transition_chain(conn, approval_id, rec)
            if rec.idempotency_key != idempotency_key or rec.plan_hash != expected_plan_hash:
                raise IntegrityViolationError("UNKNOWN transition integrity mismatch.")
            if rec.status == "UNKNOWN":
                conn.execute("COMMIT;")
                return rec
            if rec.status != "EXECUTING":
                conn.execute("COMMIT;")
                return rec
            self._append_transition_event(
                conn,
                approval_id=approval_id,
                previous_status="EXECUTING",
                new_status="UNKNOWN",
                plan_hash=rec.plan_hash,
                idempotency_key=idempotency_key,
                event_timestamp=now,
                prev_events=events,
            )
            conn.execute(
                """
                UPDATE approval_requests
                SET status = 'UNKNOWN', error_details = ?
                WHERE approval_id = ? AND idempotency_key = ? AND status = 'EXECUTING';
                """,
                (error_details, approval_id, idempotency_key),
            )
            conn.execute("COMMIT;")
            return self.get_approval(approval_id)
        except Exception:
            conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    def list_approvals(self, limit: int = 50) -> list[ApprovalRecord]:
        conn = self._connect()
        try:
            cur = conn.execute(
                """
                SELECT approval_id, operation_id, thread_id, schema_policy_version,
                       operation_type, target_table, normalized_sql, parameters_json,
                       plan_hash, snapshot_fingerprint, approved_max_rows, risk_level,
                       requested_by, approver_id, decision, approval_decision_mac,
                       auth_mode, status, created_at, expires_at, decided_at, used_at,
                       idempotency_key, lease_expires_at, pg_txid, affected_rows,
                       rejection_reason, error_details
                FROM approval_requests
                ORDER BY created_at DESC
                LIMIT ?;
                """,
                (limit,),
            )
            return [self._row_to_record(r) for r in cur.fetchall()]
        finally:
            conn.close()

    def _verify_receipt_contents(self, rec: ApprovalRecord, receipt_row: tuple) -> bool:
        (
            r_idem,
            r_app_id,
            r_op_id,
            r_plan_hash,
            r_op_type,
            r_target,
            r_outcome,
            r_rows,
            _r_txid,
            r_mac,
            _r_ts,
        ) = receipt_row
        if (
            str(r_idem) != rec.idempotency_key
            or r_app_id != rec.approval_id
            or r_op_id != rec.operation_id
            or r_plan_hash != rec.plan_hash
            or r_op_type != rec.operation_type
            or r_target != rec.target_table
            or r_outcome != "COMMITTED"
            or r_rows < 0
            or r_rows > rec.approved_max_rows
        ):
            return False

        expected_mac = compute_receipt_mac(
            idempotency_key=str(r_idem),
            approval_id=r_app_id,
            operation_id=r_op_id,
            plan_hash=r_plan_hash,
            operation_type=r_op_type,
            target_table=r_target,
            execution_outcome=r_outcome,
            affected_rows=int(r_rows),
            secret=self._receipt_secret,
        )
        return hmac.compare_digest(r_mac, expected_mac)

    def reconcile_executions(
        self,
        reconciler_conn_factory: Callable[[], Any] = get_reconciler_connection,
    ) -> list[dict[str, Any]]:
        """
        Non-autocommit, advisory-lock-fenced reconciler for stale EXECUTING leases
        and unresolved UNKNOWN records. Holds PostgreSQL advisory lock OPEN across
        both receipt inspection and SQLite state transition commit.
        """
        now = _utc_now()
        max_grace = int(os.getenv("EXECUTION_MAX_GRACE_SECONDS", "180"))
        conn = self._connect()
        candidates: list[ApprovalRecord] = []
        try:
            cur = conn.execute(
                """
                SELECT approval_id, operation_id, thread_id, schema_policy_version,
                       operation_type, target_table, normalized_sql, parameters_json,
                       plan_hash, snapshot_fingerprint, approved_max_rows, risk_level,
                       requested_by, approver_id, decision, approval_decision_mac,
                       auth_mode, status, created_at, expires_at, decided_at, used_at,
                       idempotency_key, lease_expires_at, pg_txid, affected_rows,
                       rejection_reason, error_details
                FROM approval_requests
                WHERE (status = 'EXECUTING' AND lease_expires_at IS NOT NULL AND lease_expires_at <= ?)
                   OR status = 'UNKNOWN';
                """,
                (now.isoformat(),),
            )
            for row in cur.fetchall():
                candidates.append(self._row_to_record(row))
        finally:
            conn.close()

        results: list[dict[str, Any]] = []
        for rec in candidates:
            if not rec.idempotency_key:
                continue
            lock_hi, lock_lo = derive_advisory_lock_keys(rec.idempotency_key)
            pg_conn = None
            try:
                pg_conn = reconciler_conn_factory()
                pg_conn.autocommit = False
                with pg_conn.cursor() as pg_cur:
                    pg_cur.execute("SET LOCAL statement_timeout = '5s';")
                    pg_cur.execute(
                        "SELECT pg_catalog.pg_try_advisory_xact_lock(%s, %s);",
                        (lock_hi, lock_lo),
                    )
                    locked = bool(pg_cur.fetchone()[0])
                    if not locked:
                        pg_conn.rollback()
                        # Original transaction (or colliding lock holder) still active; never infer rollback
                        if rec.status == "EXECUTING" and rec.used_at and (now - rec.used_at).total_seconds() > max_grace:
                            self.mark_unknown_execution(
                                approval_id=rec.approval_id,
                                idempotency_key=rec.idempotency_key,
                                expected_plan_hash=rec.plan_hash,
                                error_details="Advisory lock remained busy past EXECUTION_MAX_GRACE_SECONDS.",
                            )
                            results.append({"approval_id": rec.approval_id, "action": "ESCALATED_UNKNOWN"})
                        else:
                            results.append({"approval_id": rec.approval_id, "action": "DEFERRED_LOCK_BUSY"})
                        continue

                    # Keep PG transaction OPEN while checking receipt AND updating SQLite!
                    pg_cur.execute(
                        "SELECT * FROM governance.check_execution_receipt(%s::uuid);",
                        (rec.idempotency_key,),
                    )
                    receipt_row = pg_cur.fetchone()

                    if receipt_row is not None:
                        if self._verify_receipt_contents(rec, receipt_row):
                            affected_rows = int(receipt_row[7])
                            pg_txid = int(receipt_row[8])
                            self.complete_execution_idempotent(
                                approval_id=rec.approval_id,
                                idempotency_key=rec.idempotency_key,
                                expected_plan_hash=rec.plan_hash,
                                affected_rows=affected_rows,
                                pg_txid=pg_txid,
                            )
                            self.audit_logger.log_event(
                                operation_id=rec.operation_id,
                                approval_id=rec.approval_id,
                                actor_id="sql_agent_reconciler",
                                auth_mode=rec.auth_mode,
                                operation_type=rec.operation_type,
                                target_table=rec.target_table,
                                normalized_sql=rec.normalized_sql,
                                plan_hash=rec.plan_hash,
                                parameters=rec.parameters,
                                status="EXECUTED",
                                affected_rows=affected_rows,
                                success=True,
                                transaction_outcome="RECONCILED_COMMITTED",
                            )
                            results.append({"approval_id": rec.approval_id, "action": "RECONCILED_EXECUTED"})
                        else:
                            self.mark_unknown_execution(
                                approval_id=rec.approval_id,
                                idempotency_key=rec.idempotency_key,
                                expected_plan_hash=rec.plan_hash,
                                error_details="Execution receipt failed content or HMAC verification.",
                            )
                            results.append({"approval_id": rec.approval_id, "action": "RECEIPT_INVALID_UNKNOWN"})
                    else:
                        # Lock acquired + PG txn ended + receipt absent -> confirmed NOT committed
                        self.fail_execution_idempotent(
                            approval_id=rec.approval_id,
                            idempotency_key=rec.idempotency_key,
                            expected_plan_hash=rec.plan_hash,
                            error_details="Reconciled: fenced lock acquired with no execution receipt in PostgreSQL.",
                        )
                        self.audit_logger.log_event(
                            operation_id=rec.operation_id,
                            approval_id=rec.approval_id,
                            actor_id="sql_agent_reconciler",
                            auth_mode=rec.auth_mode,
                            operation_type=rec.operation_type,
                            target_table=rec.target_table,
                            normalized_sql=rec.normalized_sql,
                            plan_hash=rec.plan_hash,
                            parameters=rec.parameters,
                            status="FAILED",
                            affected_rows=0,
                            success=False,
                            error_details="Confirmed no PostgreSQL receipt after transaction ended.",
                            transaction_outcome="RECONCILED_ROLLED_BACK",
                        )
                        results.append({"approval_id": rec.approval_id, "action": "RECONCILED_FAILED"})

                    # Release PG advisory lock only AFTER SQLite transition commits
                    pg_conn.commit()

            except Exception as exc:
                if pg_conn is not None:
                    try:
                        pg_conn.rollback()
                    except Exception:
                        pass
                if rec.status == "EXECUTING":
                    self.mark_unknown_execution(
                        approval_id=rec.approval_id,
                        idempotency_key=rec.idempotency_key,
                        expected_plan_hash=rec.plan_hash,
                        error_details=f"Reconciliation failed / PG unreachable: {exc}",
                    )
                results.append({"approval_id": rec.approval_id, "action": "UNKNOWN_UNREACHABLE", "error": str(exc)})
            finally:
                if pg_conn is not None:
                    try:
                        pg_conn.close()
                    except Exception:
                        pass

        return results

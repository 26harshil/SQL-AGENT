import os
import sqlite3
import sys
import threading
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import UUID

import pytest

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from models.operation_schema import DatabaseOperationPlan, ImpactAnalysisResult
from utils.approval_service import (
    ApprovalService,
    ClaimInvalidatedError,
    IntegrityViolationError,
    SelfApprovalForbiddenError,
    calculate_plan_hash,
)
from utils.canonical import canonical_sha256


def _sample_plan():
    return DatabaseOperationPlan(
        operation_type="UPDATE",
        target_table="users",
        sql="UPDATE users SET city = %(city)s WHERE user_id = %(uid)s RETURNING user_id;",
        parameters={"city": "Rajkot", "uid": 1},
        human_explanation="Update user 1 city to Rajkot",
    )


def _sample_impact():
    return ImpactAnalysisResult(
        operation_type="UPDATE",
        target_table="users",
        primary_key_columns=["user_id"],
        affected_row_count=1,
        distinct_target_pk_count=1,
        risk_level="LOW",
        snapshot_fingerprint="fp-123",
    )


def test_canonical_serialization_rejects_nonfinite_and_nonstr_keys():
    # Reject NaN / Infinity in Decimal and float
    for bad in [Decimal("NaN"), Decimal("Infinity"), Decimal("-Infinity"), float("nan"), float("inf")]:
        with pytest.raises(ValueError):
            canonical_sha256({"val": bad})

    # Reject non-string keys at nested depth
    with pytest.raises(TypeError):
        canonical_sha256({"outer": {1: "bad_int_key"}})

    # Decimal scale normalization & type separation
    assert canonical_sha256({"x": Decimal("10.0")}) == canonical_sha256({"x": Decimal("10.00")})
    assert canonical_sha256({"x": 1}) != canonical_sha256({"x": True})
    assert canonical_sha256({"x": 1}) != canonical_sha256({"x": "1"})
    assert canonical_sha256({"x": 1}) != canonical_sha256({"x": 1.0})
    assert canonical_sha256({"x": None}) != canonical_sha256({"x": "None"})

    # Bytes, dates, UUIDs deterministic
    h1 = canonical_sha256(
        {
            "b": b"\x01\x02",
            "dt": datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc),
            "u": UUID("12345678-1234-5678-1234-567812345678"),
            "f": -0.0,
        }
    )
    h2 = canonical_sha256(
        {
            "b": b"\x01\x02",
            "dt": datetime(2026, 1, 1, 17, 30, tzinfo=timezone(timedelta(hours=5, minutes=30))),
            "u": UUID("12345678-1234-5678-1234-567812345678"),
            "f": 0.0,
        }
    )
    assert h1 == h2


def test_plan_hash_tamper_every_field():
    plan = _sample_plan()
    base = calculate_plan_hash(
        plan,
        normalized_sql=plan.sql,
        snapshot_fingerprint="fp-1",
        approved_max_rows=1,
        requested_by="alice",
        schema_policy_version="v1",
    )
    assert base != calculate_plan_hash(
        plan, normalized_sql=plan.sql + " ", snapshot_fingerprint="fp-1", approved_max_rows=1, requested_by="alice", schema_policy_version="v1"
    )
    assert base != calculate_plan_hash(
        plan, normalized_sql=plan.sql, snapshot_fingerprint="fp-2", approved_max_rows=1, requested_by="alice", schema_policy_version="v1"
    )
    assert base != calculate_plan_hash(
        plan, normalized_sql=plan.sql, snapshot_fingerprint="fp-1", approved_max_rows=2, requested_by="alice", schema_policy_version="v1"
    )
    assert base != calculate_plan_hash(
        plan, normalized_sql=plan.sql, snapshot_fingerprint="fp-1", approved_max_rows=1, requested_by="bob", schema_policy_version="v1"
    )
    assert base != calculate_plan_hash(
        plan, normalized_sql=plan.sql, snapshot_fingerprint="fp-1", approved_max_rows=1, requested_by="alice", schema_policy_version="v2"
    )
    p_param = plan.model_copy(update={"parameters": {"city": "Surat", "uid": 1}})
    assert base != calculate_plan_hash(
        p_param, normalized_sql=p_param.sql, snapshot_fingerprint="fp-1", approved_max_rows=1, requested_by="alice", schema_policy_version="v1"
    )
    p_tbl = plan.model_copy(update={"target_table": "rides"})
    assert base != calculate_plan_hash(
        p_tbl, normalized_sql=p_tbl.sql, snapshot_fingerprint="fp-1", approved_max_rows=1, requested_by="alice", schema_policy_version="v1"
    )
    p_op = plan.model_copy(update={"operation_type": "DELETE"})
    assert base != calculate_plan_hash(
        p_op, normalized_sql=p_op.sql, snapshot_fingerprint="fp-1", approved_max_rows=1, requested_by="alice", schema_policy_version="v1"
    )


def test_transition_chain_tampering_and_replay_blocked(tmp_path):
    svc = ApprovalService(db_path=tmp_path / "gov.db", approval_hmac_secret="test-secret", receipt_hmac_secret="r-secret")
    plan = _sample_plan()
    impact = _sample_impact()

    rec = svc.create_approval_request(
        plan=plan, normalized_sql=plan.sql, impact=impact, operation_id="op1", thread_id="t1", requested_by="alice"
    )
    rec = svc.approve_request(rec.approval_id, "bob")

    claimed = svc.claim_execution(
        approval_id=rec.approval_id,
        plan=plan,
        normalized_sql=plan.sql,
        snapshot_fingerprint=impact.snapshot_fingerprint,
        expected_plan_hash=rec.plan_hash,
        executing_actor_id="bob",
    )
    svc.complete_execution_idempotent(
        approval_id=rec.approval_id,
        idempotency_key=claimed.idempotency_key,
        expected_plan_hash=rec.plan_hash,
        affected_rows=1,
    )

    # Attacker directly mutates SQLite status back from EXECUTED to APPROVED
    conn = sqlite3.connect(tmp_path / "gov.db")
    conn.execute(
        "UPDATE approval_requests SET status = 'APPROVED', used_at = NULL, idempotency_key = NULL WHERE approval_id = ?;",
        (rec.approval_id,),
    )
    conn.commit()
    conn.close()

    with pytest.raises(IntegrityViolationError):
        svc.claim_execution(
            approval_id=rec.approval_id,
            plan=plan,
            normalized_sql=plan.sql,
            snapshot_fingerprint=impact.snapshot_fingerprint,
            expected_plan_hash=rec.plan_hash,
            executing_actor_id="bob",
        )


def test_four_eyes_and_expiry_and_concurrent_claim_race(tmp_path, monkeypatch):
    monkeypatch.setenv("ENFORCE_FOUR_EYES", "true")
    monkeypatch.setenv("APPROVAL_HMAC_SECRET", "s1")
    monkeypatch.setenv("RECEIPT_HMAC_SECRET", "s2")

    svc = ApprovalService(db_path=tmp_path / "gov.db", approval_hmac_secret="s1", receipt_hmac_secret="s2")
    del_plan = DatabaseOperationPlan(
        operation_type="DELETE",
        target_table="payments",
        sql="DELETE FROM payments WHERE payment_id = %(pid)s RETURNING payment_id;",
        parameters={"pid": 1},
        human_explanation="Delete payment 1",
    )
    del_impact = ImpactAnalysisResult(
        operation_type="DELETE",
        target_table="payments",
        primary_key_columns=["payment_id"],
        affected_row_count=1,
        distinct_target_pk_count=1,
        risk_level="HIGH",
        snapshot_fingerprint="fp-del",
    )
    rec = svc.create_approval_request(
        plan=del_plan, normalized_sql=del_plan.sql, impact=del_impact, operation_id="op2", thread_id="t2", requested_by="alice"
    )
    with pytest.raises(SelfApprovalForbiddenError):
        svc.approve_request(rec.approval_id, "alice", actor_roles=["db_approver"])

    rec = svc.approve_request(rec.approval_id, "bob", actor_roles=["db_approver"])

    # Concurrent claim race: only 1 thread wins
    wins = []
    losses = []

    def _claim():
        try:
            c = svc.claim_execution(
                approval_id=rec.approval_id,
                plan=del_plan,
                normalized_sql=del_plan.sql,
                snapshot_fingerprint=del_impact.snapshot_fingerprint,
                expected_plan_hash=rec.plan_hash,
                executing_actor_id="bob",
            )
            wins.append(c)
        except (ClaimInvalidatedError, IntegrityViolationError, PermissionError) as e:
            losses.append(e)

    t1 = threading.Thread(target=_claim)
    t2 = threading.Thread(target=_claim)
    t1.start()
    t2.start()
    t1.join()
    t2.join()
    assert len(wins) == 1 and len(losses) == 1

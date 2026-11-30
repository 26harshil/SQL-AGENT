from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from backend.main import app
from backend.dependencies.auth import ActorContext


@pytest.fixture()
def client():
    return TestClient(app)


def test_health_endpoint_returns_structured_status(client: TestClient):
    with (
        patch("backend.api.v1.health.DatabaseUtil.get_connection", side_effect=RuntimeError("offline")),
        patch("backend.api.v1.health.subprocess.run", side_effect=FileNotFoundError("no docker")),
    ):
        resp = client.get("/api/v1/health")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] in ("healthy", "degraded")
    assert "components" in data
    names = {c["name"] for c in data["components"]}
    assert {"postgresql", "governance_store", "docker_sandbox"}.issubset(names)


def test_auth_login_sets_jwt_and_csrf_cookies(client: TestClient):
    resp = client.post(
        "/api/v1/auth/login",
        json={"username": "alice_approver", "password": "", "roles": ["db_reader", "db_approver"]},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["actor_id"] == "alice_approver"
    assert body["csrf_token"]
    assert "sql_agent_session" in resp.cookies
    assert "sql_agent_csrf" in resp.cookies

    # State-changing request with cookie MUST fail without X-CSRF-Token
    bad_post = client.post(
        "/api/v1/etl/extract",
        json={"url": "https://example.com/data.json", "output_filename": "test_out", "output_format": "csv"},
    )
    assert bad_post.status_code == 403


def test_etl_ssrf_blocks_loopback_and_metadata(client: TestClient):
    # Clear cookies so demo mode is used
    client.cookies.clear()
    for blocked_url in (
        "http://127.0.0.1:8000/secret",
        "http://localhost:5432/",
        "http://169.254.169.254/latest/meta-data/",
    ):
        resp = client.post(
            "/api/v1/etl/extract",
            json={"url": blocked_url, "output_filename": "ssrf_test", "output_format": "csv"},
        )
        assert resp.status_code == 403


def test_schema_tables_supports_dynamic_tables(client: TestClient):
    fake_meta = {
        "schema_name": "public",
        "tables": {
            "custom_analytics_table": {
                "columns": {
                    "id": {"data_type": "integer", "udt_name": "int4", "is_nullable": False, "column_default": "nextval('seq')", "is_generated": False, "ordinal_position": 1},
                    "metric_name": {"data_type": "text", "udt_name": "text", "is_nullable": False, "column_default": None, "is_generated": False, "ordinal_position": 2},
                },
                "primary_keys": ["id"],
                "unique_constraints": [],
                "foreign_keys": [],
                "referenced_by": [],
                "enabled_triggers": [],
            }
        },
    }
    with patch("backend.services.schema_service.DatabaseUtil.get_mutation_metadata", return_value=fake_meta):
        resp = client.get("/api/v1/schema/tables")
        assert resp.status_code == 200
        tables = resp.json()["tables"]
        assert len(tables) == 1
        assert tables[0]["name"] == "custom_analytics_table"


def test_approve_rejects_mismatched_plan_hash(client: TestClient, tmp_path: Path):
    from backend.services.operation_draft_service import OperationDraftService
    from models.approval_schema import ApprovalRecord

    svc = OperationDraftService(db_path=tmp_path / "gov.db")
    svc._save_session(
        operation_id="op-1",
        thread_id="th-1",
        approval_id="app-1",
        actor_id="alice",
        user_request="update user",
        preview={"operation_id": "op-1", "thread_id": "th-1", "operation_type": "UPDATE", "target_table": "users", "status": "PENDING_APPROVAL"},
    )
    now = datetime.now(timezone.utc)
    fake_rec = ApprovalRecord(
        approval_id="app-1",
        operation_id="op-1",
        thread_id="th-1",
        schema_policy_version="2026-11-v1",
        operation_type="UPDATE",
        target_table="users",
        normalized_sql="UPDATE users SET city = %(u_0)s WHERE user_id = %(w_0)s RETURNING user_id",
        parameters={"u_0": "Surat", "w_0": 1},
        plan_hash="real-hash-123",
        snapshot_fingerprint="fp-123",
        approved_max_rows=1,
        risk_level="LOW",
        requested_by="alice",
        status="PENDING",
        created_at=now,
        expires_at=now + timedelta(minutes=10),
    )
    with patch.object(svc.approval_svc, "get_approval", return_value=fake_rec):
        with pytest.raises(PermissionError, match="plan hash"):
            svc.approve_operation(
                "op-1",
                approval_id="app-1",
                plan_hash="tampered-hash",
                actor=ActorContext(actor_id="bob", roles=["db_approver"], auth_mode="jwt"),
            )


def test_dashboard_and_history_endpoints(client: TestClient):
    resp_dash = client.get("/api/v1/dashboard/summary")
    assert resp_dash.status_code == 200
    assert "total_sql_executions" in resp_dash.json()

    resp_hist = client.get("/api/v1/history")
    assert resp_hist.status_code == 200
    assert "items" in resp_hist.json()

    resp_audit = client.get("/api/v1/audit")
    assert resp_audit.status_code == 200
    assert "items" in resp_audit.json()

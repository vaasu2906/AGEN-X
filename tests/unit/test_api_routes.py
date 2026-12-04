"""Unit tests for FastAPI routes (Workflow runs, SWE Agent, Automations, Auth)."""
from unittest.mock import patch

from fastapi.testclient import TestClient

from src.agents.specialized.swe_agent import SweAgentManager
from src.api.auth import UserSessionManager
from src.api.main import app


def test_health_and_tools():
    client = TestClient(app)
    resp = client.get("/api/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "healthy"

    tools_resp = client.get("/api/tools")
    assert tools_resp.status_code == 200
    assert "email" in tools_resp.json()["tools"]


def test_auth_endpoints(tmp_path, monkeypatch):
    from src.api import routes

    monkeypatch.setattr(routes, "user_manager", UserSessionManager(store_path=tmp_path / "users.json"))
    client = TestClient(app)

    me_unauth = client.get("/api/auth/me")
    assert me_unauth.status_code == 401

    signup_resp = client.post(
        "/api/auth/signup",
        json={"name": "User Alpha", "email": "alpha@example.com", "password": "Password1!"},
    )
    assert signup_resp.status_code == 200
    assert signup_resp.json()["authenticated"] is True
    assert signup_resp.json()["user"]["email"] == "alpha@example.com"

    me_resp = client.get("/api/auth/me")
    assert me_resp.status_code == 200
    assert me_resp.json()["user"]["email"] == "alpha@example.com"

    logout_resp = client.post("/api/auth/logout")
    assert logout_resp.status_code == 200
    assert logout_resp.json()["authenticated"] is False
    assert client.get("/api/auth/me").status_code == 401

    login_resp = client.post(
        "/api/auth/login",
        json={"email": "alpha@example.com", "password": "Password1!"},
    )
    assert login_resp.status_code == 200
    assert login_resp.json()["user"]["email"] == "alpha@example.com"


def test_swe_agent_endpoints(tmp_path, monkeypatch):
    from src.api import routes

    isolated_manager = SweAgentManager(
        store_path=tmp_path / "swe_runs.json",
        workspaces_dir=tmp_path / "workspaces",
    )
    monkeypatch.setattr(routes, "swe_manager", isolated_manager)
    client = TestClient(app)

    with patch.object(isolated_manager, "_execute_resolution_safe"):
        resolve_resp = client.post(
            "/api/swe/resolve",
            json={
                "issue_url": "https://github.com/acme/demo/issues/42",
                "run_tests": True,
                "auto_pr": True,
                "background": False,
            },
        )
    assert resolve_resp.status_code == 200
    data = resolve_resp.json()
    run_id = data["run_id"]

    get_resp = client.get(f"/api/swe/runs/{run_id}")
    assert get_resp.status_code == 200
    assert get_resp.json()["run_id"] == run_id

    list_resp = client.get("/api/swe/runs")
    assert list_resp.status_code == 200
    assert len(list_resp.json()["runs"]) == 1


def test_automations_endpoints(tmp_path, monkeypatch):
    from src.api import routes
    from src.orchestrator.scheduler import AutomationScheduler

    monkeypatch.setattr(
        routes,
        "scheduler",
        AutomationScheduler(run_fn=routes.engine.run, store_path=tmp_path / "automations.json"),
    )
    client = TestClient(app)
    create_resp = client.post(
        "/api/automations",
        json={"goal": "Query overdue invoices every 5 minutes", "interval_seconds": 300},
    )
    assert create_resp.status_code == 200
    auto_id = create_resp.json()["id"]

    list_resp = client.get("/api/automations")
    assert list_resp.status_code == 200
    assert any(a["id"] == auto_id for a in list_resp.json()["automations"])

    patch_resp = client.patch(f"/api/automations/{auto_id}", json={"enabled": False})
    assert patch_resp.status_code == 200
    assert patch_resp.json()["enabled"] is False

    del_resp = client.delete(f"/api/automations/{auto_id}")
    assert del_resp.status_code == 200

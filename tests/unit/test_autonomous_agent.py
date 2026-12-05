"""Unit & integration tests for the Autonomous Antigravity Agent & Project Scaffolder."""
from pathlib import Path
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from src.agents.autonomous import AutonomousAgentEngine
from src.api.main import app
from src.governance.approval_gate import ApprovalGate
from src.llm.client import LLMUnavailableError
from src.llm.providers import LLMSettingsStore
from src.memory.session_memory import SessionMemory
from src.observability.audit_logger import AuditLogger


def _make_engine(tmp_path: Path, gateway=None) -> AutonomousAgentEngine:
    if gateway is None:
        gateway = Mock()
        gateway.chat.side_effect = LLMUnavailableError("offline unit-test gateway")
    return AutonomousAgentEngine(
        store_path=tmp_path / "sessions.json",
        sandbox_root=tmp_path / "sandboxes",
        gateway=gateway,
        gate=ApprovalGate(),
        auditor=AuditLogger(log_path=tmp_path / "audit.jsonl"),
        memory=SessionMemory(store_path=tmp_path / "memory.json"),
    )


class TestAutonomousProjectGeneration:
    def test_single_prompt_scaffolds_working_todo_app_with_auth_and_passing_tests(self, tmp_path):
        engine = _make_engine(tmp_path)
        sess = engine.run_message(
            session_id=None,
            message="build a todo app with auth and tests",
            background=False,
        )

        assert sess.status == "completed"
        assert sess.generated_project is not None
        proj = sess.generated_project
        assert proj["tests_passed"] is True
        assert "app/main.py" in proj["files"]
        assert "app/auth.py" in proj["files"]
        assert "tests/test_app.py" in proj["files"]
        assert "README.md" in proj["files"]
        assert "requirements.txt" in proj["files"]
        assert Path(proj["path"], "app", "main.py").exists()
        assert len(sess.tasks) >= 4
        assert all(t["status"] == "done" for t in sess.tasks)
        assert engine.auditor.verify_integrity() is True

        # Follow-up turn operates on the same generated project
        sess2 = engine.run_message(
            session_id=sess.session_id,
            message="run tests again",
            background=False,
        )
        assert sess2.status == "completed"
        assert len(sess2.messages) == 4


class TestAutonomousPermissionAndObserveRevise:
    def test_email_action_requires_approval_and_executes_when_approved(self, tmp_path):
        engine = _make_engine(tmp_path)
        sess = engine.run_message(
            session_id=None,
            message="Send an email to target.user@example.org with subject Update and body Done",
            background=False,
        )
        assert sess.status == "awaiting_approval"
        assert sess.pending_approval is not None
        assert sess.pending_approval["category"] == "send_email"

        resumed = engine.approve_pending_action(sess.session_id, approved=True)
        assert resumed.status == "completed"
        assert resumed.pending_approval is None
        assert "target.user@example.org" in resumed.messages[-1]["content"]

    def test_llm_plan_execute_observe_revise_loop(self, tmp_path):
        mock_gw = Mock()
        step1 = Mock()
        step1.text = (
            '{"thought": "Write script and run it", '
            '"tasks": [{"id": "t1", "title": "Write script", "status": "in_progress"}], '
            '"action": {"type": "tool", "tool": "filesystem", '
            '"args": {"operation": "read_file", "path": "missing.txt"}}}'
        )
        step2 = Mock()
        step2.text = (
            '{"thought": "Observed FileNotFoundError, revising to create the file instead", '
            '"tasks": [{"id": "t1", "title": "Create missing.txt", "status": "in_progress"}], '
            '"action": {"type": "tool", "tool": "filesystem", '
            '"args": {"operation": "write_file", "path": "missing.txt", "content": "recovered"}}}'
        )
        step3 = Mock()
        step3.text = (
            '{"thought": "File created cleanly", '
            '"tasks": [{"id": "t1", "title": "Create missing.txt", "status": "done"}], '
            '"action": {"type": "finish", "summary": "Created missing.txt after observing initial error."}}'
        )
        mock_gw.chat.side_effect = [step1, step2, step3]

        engine = _make_engine(tmp_path, gateway=mock_gw)
        sess = engine.run_message(
            session_id=None,
            message="Create missing.txt if absent",
            background=False,
        )

        assert mock_gw.chat.call_count == 3
        assert sess.status == "completed"
        assert "missing.txt" in sess.messages[-1]["content"]
        assert (Path(sess.workspace_dir) / "missing.txt").read_text(encoding="utf-8") == "recovered"


class TestAutonomousAndSettingsAPI:
    def test_agent_endpoints_and_llm_settings_and_audit(self, tmp_path, monkeypatch):
        from src.api import routes

        engine = _make_engine(tmp_path)
        store = LLMSettingsStore(store_path=tmp_path / "llm.json")
        monkeypatch.setattr(routes, "autonomous_engine", engine)
        monkeypatch.setattr(routes, "llm_settings_store", store)
        monkeypatch.setattr(routes, "audit_logger", engine.auditor)

        client = TestClient(app)

        # Create session & build app
        s_resp = client.post("/api/agent/sessions", json={"title": "Todo App"})
        assert s_resp.status_code == 200
        sid = s_resp.json()["session_id"]

        msg_resp = client.post(
            f"/api/agent/sessions/{sid}/message",
            json={"message": "build a todo app with auth and tests", "background": False},
        )
        assert msg_resp.status_code == 200
        data = msg_resp.json()
        assert data["status"] == "completed"
        assert data["generated_project"]["tests_passed"] is True

        # Read generated file via API
        file_resp = client.get(f"/api/agent/sessions/{sid}/files", params={"path": "README.md"})
        assert file_resp.status_code == 200
        assert "Todo App" in file_resp.json()["content"]

        # Stream SSE events
        stream_resp = client.get(f"/api/agent/sessions/{sid}/stream", params={"since_id": 0})
        assert stream_resp.status_code == 200
        assert "turn_complete" in stream_resp.text

        # Switch LLM provider via settings endpoint
        put_llm = client.put(
            "/api/settings/llm",
            json={"active_provider": "hermes", "hermes_model": "hermes3:8b"},
        )
        assert put_llm.status_code == 200
        assert put_llm.json()["active_provider"] == "hermes"

        # Check hash-chained audit endpoint
        audit_resp = client.get("/api/audit", params={"run_id": sid})
        assert audit_resp.status_code == 200
        assert audit_resp.json()["integrity_ok"] is True
        assert len(audit_resp.json()["entries"]) > 0

    def test_llm_loop_returns_plain_markdown_or_cpp_code_without_crashing(self, tmp_path):
        mock_gw = Mock()
        mock_gw.chat.return_value = Mock(
            text=(
                "Here is 2D DP in C++:\n```cpp\n"
                "#include <vector>\nusing namespace std;\n"
                "int solve(int n, int m) {\n    vector<vector<int>> dp(n, vector<int>(m, 0));\n    return dp[n-1][m-1];\n}\n```"
            )
        )
        engine = _make_engine(tmp_path, gateway=mock_gw)
        sess = engine.run_message(
            session_id=None,
            message="write me the code for 2d dp in cpp",
            background=False,
        )
        assert sess.status == "completed"
        assert "vector<vector<int>> dp" in sess.messages[-1]["content"]

    def test_orphaned_running_session_recovers_on_load(self, tmp_path):
        import json as _json
        from src.agents.autonomous import AgentSession

        store = tmp_path / "sessions.json"
        orphan = AgentSession(session_id="sess_orphan1", title="Stuck", status="running")
        store.write_text(_json.dumps([orphan.to_dict()]), encoding="utf-8")

        reloaded = _make_engine(tmp_path)
        sess = reloaded.get_session("sess_orphan1")
        assert sess is not None
        assert sess.status == "failed"
        assert any("server restart" in (m.get("content") or "") for m in sess.messages)

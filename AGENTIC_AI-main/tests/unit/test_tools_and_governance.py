"""Unit tests for sandboxed coding tools, safety gates, hash-chained audit log, and memory."""
import sys
from unittest.mock import Mock, patch

import pytest

from src.governance.approval_gate import ApprovalGate, ApprovalRequiredError, SandboxViolationError
from src.governance.rbac import RBACPolicy
from src.memory.session_memory import SessionMemory
from src.memory.vector_store import VectorStore
from src.observability.audit_logger import AuditLogger
from src.observability.cost_meter import CostMeter
from src.observability.tracer import recent_spans, start_span
from src.tools.connectors.filesystem_connector import FilesystemConnector
from src.tools.connectors.github_connector import GitHubConnector
from src.tools.connectors.shell_connector import ShellConnector
from src.tools.connectors.web_search_connector import WebSearchConnector


class TestFilesystemConnector:
    def test_write_read_edit_search_list_delete(self, tmp_path):
        fs = FilesystemConnector(sandbox_root=tmp_path)
        w = fs.run({"operation": "write_file", "path": "app/main.py", "content": "print('old')\n"})
        assert "Wrote" in w["confirmation"]

        r = fs.run({"operation": "read_file", "path": "app/main.py"})
        assert "old" in r["content"]

        fs.run({"operation": "edit_file", "path": "app/main.py", "search": "old", "replace": "new"})
        r2 = fs.run({"operation": "read_file", "path": "app/main.py"})
        assert "new" in r2["content"]

        s = fs.run({"operation": "search_files", "pattern": "new"})
        assert len(s["matches"]) == 1

        lst = fs.run({"operation": "list_dir"})
        assert any(e["path"] == "app/main.py" for e in lst["entries"])

        fs.run({"operation": "delete_file", "path": "app/main.py"})
        with pytest.raises(FileNotFoundError):
            fs.run({"operation": "read_file", "path": "app/main.py"})

    def test_blocks_path_traversal_escape(self, tmp_path):
        fs = FilesystemConnector(sandbox_root=tmp_path)
        with pytest.raises(SandboxViolationError):
            fs.run({"operation": "read_file", "path": "../../etc/passwd"})


class TestShellConnector:
    def test_executes_command_in_sandbox(self, tmp_path):
        shell = ShellConnector(sandbox_root=tmp_path)
        res = shell.run({"command": f'"{sys.executable}" -c "print(2 + 3)"'})
        assert res["exit_code"] == 0
        assert res["stdout"].strip() == "5"

    def test_blocks_hazardous_command(self, tmp_path):
        shell = ShellConnector(sandbox_root=tmp_path)
        with pytest.raises(SandboxViolationError):
            shell.run({"command": "rm -rf /"})


class TestWebSearchAndGitHubConnectors:
    def test_web_search_returns_results(self):
        ws = WebSearchConnector()
        mock_resp = Mock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "Heading": "FastAPI",
            "AbstractText": "Modern Python web framework",
            "AbstractURL": "https://fastapi.tiangolo.com",
            "RelatedTopics": [],
        }
        with patch("requests.get", return_value=mock_resp):
            res = ws.run({"query": "FastAPI"})
        assert len(res["results"]) == 1
        assert res["results"][0]["title"] == "FastAPI"

    def test_github_connector_get_issue(self):
        gh = GitHubConnector()
        mock_resp = Mock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"number": 10, "title": "Sample issue"}
        with patch("requests.get", return_value=mock_resp):
            res = gh.run({"action": "get_issue", "owner": "org", "repo": "repo", "issue_number": 10})
        assert res["data"]["number"] == 10


class TestGovernanceAuditAndMemory:
    def test_approval_gate_gates_destructive_and_email_actions(self):
        gate = ApprovalGate()
        with pytest.raises(ApprovalRequiredError) as exc_info:
            gate.check_or_request("run1", "email", {"to": "u@example.com"})
        req = exc_info.value.approval_request
        assert req.category == "send_email"

        # Approve and verify retry passes once
        gate.resolve(req.id, approved=True)
        assert gate.check_or_request("run1", "email", {"to": "u@example.com"}) is None

        with pytest.raises(ApprovalRequiredError) as exc2:
            gate.check_or_request("run1", "shell", {"command": "git push origin main --force"})
        assert exc2.value.approval_request.category == "force_push"

    def test_rbac_policy(self):
        rbac = RBACPolicy()
        assert rbac.check({"role": "admin"}, "anything") is True
        assert rbac.check({"role": "operator"}, "tool:shell") is True
        assert rbac.check({"role": "user"}, "tool:shell") is False

    def test_hash_chained_audit_logger_detects_tampering(self, tmp_path):
        log_file = tmp_path / "audit.jsonl"
        logger = AuditLogger(log_path=log_file)
        logger.log("r1", {"type": "plan", "goal": "build app"})
        logger.log("r1", {"type": "tool_call", "tool": "filesystem"})
        assert logger.verify_integrity() is True

        # Tamper with first line
        lines = log_file.read_text(encoding="utf-8").splitlines()
        lines[0] = lines[0].replace("build app", "tampered")
        log_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
        assert logger.verify_integrity() is False

    def test_cost_meter_tracer_and_memory(self, tmp_path):
        cm = CostMeter()
        stats = cm.record("r1", "gpt-4o-mini", 1000, 500)
        assert stats["total_tokens"] == 1500
        assert stats["cost_usd"] > 0

        with start_span("test_op"):
            pass
        assert any(s["name"] == "test_op" for s in recent_spans())

        mem = SessionMemory(store_path=tmp_path / "mem.json")
        mem.append_message("s1", "user", "hello")
        assert mem.get_messages("s1")[0]["content"] == "hello"

        vs = VectorStore(store_path=tmp_path / "vec.json")
        vs.add("d1", "fastapi todo app with jwt authentication and pytest tests")
        vs.add("d2", "invoice email reminder sqlite query")
        hits = vs.query("todo app authentication")
        assert hits[0]["id"] == "d1"

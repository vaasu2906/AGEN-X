"""Tests for Model Context Protocol (MCP) Client, Server (stdio & HTTP), Safety Gates & API."""
from __future__ import annotations

import json
import sys
from unittest.mock import Mock, patch

import pytest
from fastapi.testclient import TestClient

from src.agents.autonomous import AutonomousAgentEngine
from src.api.main import app
from src.governance.approval_gate import ApprovalGate, ApprovalRequiredError
from src.llm.gateway import ModelGateway
from src.llm.providers import LLMSettingsStore
from src.mcp.client import MCPManager, validate_mcp_server_config
from src.mcp.server import AgenxMCPServer
from src.observability.audit_logger import AuditLogger
from src.tools.bootstrap import build_default_registry
from src.tools.connectors.mcp_connector import MCPConnector


class TestMCPProtocolAndStdioSubprocess:
    def test_real_stdio_mcp_server_subprocess_handshake_discovery_tool_and_resource(self, tmp_path):
        """Spawns real `python -m src.mcp.server` subprocess over stdin/stdout JSON-RPC 2.0 pipes."""
        mgr = MCPManager(store_path=tmp_path / "mcp_servers.json")
        cfg = mgr.register_builtin_self_server()
        assert cfg.server_id == "agenx_builtin_stdio"

        probed = mgr.discover_server(cfg.server_id, timeout=25.0)
        tool_names = {t["name"] for t in probed.discovered_tools}
        assert {"database", "filesystem", "rag", "email", "github", "web_search"}.issubset(tool_names)
        assert "mcp" not in tool_names  # Self-recursion explicitly prevented
        assert any(r["uri"] == "agenx://tools" for r in probed.discovered_resources)

        # Call real 'database' tool over MCP stdio JSON-RPC pipes
        db_call = mgr.call_tool(
            server_id=cfg.server_id,
            tool_name="database",
            arguments={"operation": "query", "sql": "SELECT * FROM invoices WHERE status = 'overdue'"},
            timeout=25.0,
        )
        assert db_call.get("isError") is False
        text_payload = db_call["content"][0]["text"]
        parsed = json.loads(text_payload)
        assert parsed["row_count"] >= 1

        # Read live MCP resource over stdio pipes
        resource_res = mgr.read_resource(cfg.server_id, "agenx://tools", timeout=25.0)
        assert len(resource_res["contents"]) == 1
        res_tools = json.loads(resource_res["contents"][0]["text"])
        assert any(t["name"] == "rag" for t in res_tools)

    def test_mcp_server_enforces_approval_gate_on_destructive_or_email_tools(self, tmp_path):
        srv = AgenxMCPServer(
            registry=build_default_registry(),
            gate=ApprovalGate(),
            auditor=AuditLogger(log_path=tmp_path / "audit.jsonl"),
            auto_approve_categories=set(),
        )
        blocked_email = srv.call_tool(
            "email", {"to": "someone@example.com", "subject": "hi", "body": "test"}
        )
        assert blocked_email["isError"] is True
        assert "governance" in blocked_email["content"][0]["text"].lower()

        blocked_rm = srv.call_tool("filesystem", {"operation": "delete_file", "path": "foo.txt"})
        assert blocked_rm["isError"] is True


class TestMCPSecurityClientValidationAndHTTP:
    def test_validates_config_and_never_writes_runtime_secrets_to_disk(self, tmp_path):
        with pytest.raises(ValueError):
            validate_mcp_server_config(transport="stdio", command="python && rm -rf /")
        with pytest.raises(ValueError):
            validate_mcp_server_config(transport="http", url="ftp://bad-scheme.example.com")

        store_file = tmp_path / "mcp_servers.json"
        mgr = MCPManager(store_path=store_file)
        cfg = mgr.add_server(
            name="Remote HTTP MCP",
            transport="http",
            url="https://mcp.example.com/rpc",
            header_env_map={"Authorization": "MY_MCP_TOKEN"},
            runtime_headers={"X-Secret-Runtime": "super-secret-runtime-val"},
        )
        raw_disk = store_file.read_text(encoding="utf-8")
        assert "super-secret-runtime-val" not in raw_disk
        assert cfg.to_public_dict()["has_runtime_headers"] is True

    def test_http_mcp_client_supports_json_and_sse_responses(self, tmp_path):
        mgr = MCPManager(store_path=tmp_path / "mcp_servers.json")
        cfg = mgr.add_server(name="HTTP Test MCP", transport="http", url="http://127.0.0.1:9999/mcp")

        def fake_post(url, headers=None, json=None, timeout=None):
            method = json["method"]
            req_id = json["id"]
            resp = Mock()
            resp.raise_for_status = Mock()
            resp.headers = {"Content-Type": "text/event-stream", "Mcp-Session-Id": "sid-1"}
            if method == "initialize":
                payload = {"jsonrpc": "2.0", "id": req_id, "result": {"serverInfo": {"name": "demo-http"}}}
            elif method == "tools/list":
                payload = {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {"tools": [{"name": "echo", "inputSchema": {"type": "object"}}]},
                }
            elif method == "resources/list":
                payload = {"jsonrpc": "2.0", "id": req_id, "result": {"resources": []}}
            else:
                payload = {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {"content": [{"type": "text", "text": "echo-ok"}], "isError": False},
                }
            import json as _json

            resp.text = f"event: message\ndata: {_json.dumps(payload)}\n\n"
            return resp

        with patch("src.mcp.client.requests.post", side_effect=fake_post):
            probed = mgr.discover_server(cfg.server_id)
            assert probed.server_info["name"] == "demo-http"
            assert probed.discovered_tools[0]["name"] == "echo"

            call = mgr.call_tool(cfg.server_id, "echo", {"msg": "hello"})
            assert call["content"][0]["text"] == "echo-ok"

    def test_approval_gate_checks_destructive_mcp_remote_tool_calls(self):
        gate = ApprovalGate()
        # Safe list_tools passes
        assert gate.check_or_request("r1", "mcp", {"operation": "list_tools"}) is None
        # Destructive remote delete tool raises ApprovalRequiredError
        with pytest.raises(ApprovalRequiredError) as exc_info:
            gate.check_or_request(
                "r1",
                "mcp",
                {"operation": "call_tool", "server_id": "s1", "tool_name": "delete_file", "arguments": {"path": "x"}},
            )
        assert exc_info.value.approval_request.category == "delete_file"


class TestMCPFastAPIRoutesAndAgentIntegration:
    def test_mcp_http_server_routes_and_client_management_api(self, tmp_path, monkeypatch):
        from src.api import routes

        mgr = MCPManager(store_path=tmp_path / "mcp_servers.json")
        monkeypatch.setattr(routes, "mcp_manager", mgr)
        client = TestClient(app)

        # Call mounted root /mcp HTTP JSON-RPC server endpoint
        init_res = client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
        )
        assert init_res.status_code == 200
        assert init_res.json()["result"]["serverInfo"]["name"] == "agenx-mcp-server"

        # Call /api/mcp/server tools/list & tools/call (rag stats)
        tools_rpc = client.post("/api/mcp/server", json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        assert tools_rpc.status_code == 200
        assert any(t["name"] == "rag" for t in tools_rpc.json()["result"]["tools"])

        info_res = client.get("/api/mcp/server/info")
        assert info_res.status_code == 200
        assert "agenx" in info_res.json()["stdio_config"]["mcpServers"]

        # Register built-in stdio server and run HTTP API call through it
        reg_res = client.post("/api/mcp/servers/builtin")
        assert reg_res.status_code == 200
        sid = reg_res.json()["server"]["server_id"]

        call_res = client.post(
            f"/api/mcp/servers/{sid}/call",
            json={"tool_name": "rag", "arguments": {"operation": "stats"}},
        )
        assert call_res.status_code == 200
        assert call_res.json()["isError"] is False

        # Verify AutonomousAgentEngine shorthand mcp:<server_id>:<tool_name>
        settings = LLMSettingsStore(store_path=tmp_path / "llm.json")
        monkeypatch.setattr(routes, "llm_settings_store", settings)
        auto = AutonomousAgentEngine(
            store_path=tmp_path / "sessions.json",
            sandbox_root=tmp_path / "sandboxes",
            gateway=ModelGateway(role="planner", backend_priority=["ollama"], settings_store=settings),
        )
        auto.registry._tools["mcp"] = MCPConnector(manager=mgr)
        with patch("requests.post", side_effect=ConnectionError("offline")):
            sess = auto.run_message(None, "List MCP servers and discovered tools", background=False)
        assert sess.status == "completed"
        assert any(tc["tool"] == "mcp" for tc in sess.tool_calls)

        # Also test LLMSettings RAG config endpoint
        put_res = client.put(
            "/api/settings/llm",
            json={"rag_embedding_provider": "local", "rag_vision_model": "qwen2-vl", "rag_rerank_enabled": True},
        )
        assert put_res.status_code == 200
        assert put_res.json()["rag_vision_model"] == "qwen2-vl"
        assert put_res.json()["rag_rerank_enabled"] is True

    def test_autonomous_llm_loop_invokes_direct_mcp_qualified_tool(self, tmp_path):
        mgr = MCPManager(store_path=tmp_path / "mcp_servers.json")
        cfg = mgr.register_builtin_self_server()
        mgr.discover_server(cfg.server_id, timeout=25.0)

        settings = LLMSettingsStore(store_path=tmp_path / "llm.json")
        gw = ModelGateway(role="planner", provider="openai_compatible", settings_store=settings)
        auto = AutonomousAgentEngine(
            store_path=tmp_path / "sessions.json",
            sandbox_root=tmp_path / "sandboxes",
            gateway=gw,
        )
        auto.registry._tools["mcp"] = MCPConnector(manager=mgr)

        turns = [
            json.dumps(
                {
                    "thought": "Call overdue invoices via qualified MCP tool.",
                    "tasks": [{"id": "t1", "title": "Query MCP database", "status": "in_progress"}],
                    "action": {
                        "type": "tool",
                        "tool": f"mcp:{cfg.server_id}:database",
                        "args": {"operation": "query", "sql": "SELECT * FROM invoices WHERE status = 'overdue'"},
                    },
                }
            ),
            json.dumps(
                {
                    "thought": "Got overdue invoices from MCP server.",
                    "tasks": [{"id": "t1", "title": "Query MCP database", "status": "done"}],
                    "action": {"type": "finish", "summary": "Queried overdue invoices via MCP."},
                }
            ),
        ]

        with patch.object(gw, "chat") as mock_chat:
            mock_chat.side_effect = [Mock(text=turns[0]), Mock(text=turns[1])]
            sess = auto.run_message(None, "Check overdue invoices using MCP", background=False)

        assert sess.status == "completed"
        assert sess.tool_calls[0]["tool"] == "mcp"
        assert sess.tool_calls[0]["status"] == "succeeded"
        assert sess.tool_calls[0]["result"]["result"]["isError"] is False

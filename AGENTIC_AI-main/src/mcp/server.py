"""
AGEN-X MCP Server (JSON-RPC 2.0 over stdio and HTTP).

Exposes AGEN-X's registered tools (filesystem, shell, web_search, github, email,
database, crm, spreadsheet, coder, extractor, rag) as standard MCP Tools, plus
MCP Resources (agenx://tools, agenx://rag/documents, agenx://audit/recent) and
Prompts for Claude Desktop, Cursor, Antigravity IDE, or any MCP client.

CLI usage (stdio transport):
    python -m src.mcp.server
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(PROJECT_ROOT / ".env")

from src.governance.approval_gate import (
    ApprovalGate,
    ApprovalRequiredError,
    SandboxViolationError,
    approval_gate as default_approval_gate,
)
from src.mcp.protocol import (
    INTERNAL_ERROR,
    INVALID_PARAMS,
    INVALID_REQUEST,
    MCP_PROTOCOL_VERSION,
    METHOD_NOT_FOUND,
    PARSE_ERROR,
    SERVER_NAME,
    SERVER_VERSION,
    base_tool_to_mcp_schema,
    make_error,
    make_response,
)
from src.observability.audit_logger import AuditLogger, audit_logger as default_audit_logger
from src.rag.pipeline import MultimodalRAGPipeline, rag_pipeline as default_rag_pipeline
from src.tools.bootstrap import build_default_registry
from src.tools.registry import ToolRegistry

_PROMPTS: List[Dict[str, Any]] = [
    {
        "name": "autonomous_project",
        "description": "Design, scaffold, and test a complete runnable software project in AGEN-X sandbox.",
        "arguments": [
            {"name": "goal", "description": "High-level project description", "required": True}
        ],
    },
    {
        "name": "multimodal_rag_qa",
        "description": "Answer a question strictly grounded in indexed documents, code, tables, and images.",
        "arguments": [
            {"name": "question", "description": "User question", "required": True},
            {"name": "modality", "description": "Optional modality filter", "required": False},
        ],
    },
    {
        "name": "github_swe_fix",
        "description": "Analyze a GitHub issue URL, write a tested fix, and open a PR on a fork.",
        "arguments": [
            {"name": "issue_url", "description": "GitHub issue URL", "required": True}
        ],
    },
]


class AgenxMCPServer:
    """Protocol-compliant MCP Server exposing AGEN-X tools, RAG resources, and safety gates."""

    def __init__(
        self,
        registry: Optional[ToolRegistry] = None,
        rag: Optional[MultimodalRAGPipeline] = None,
        gate: Optional[ApprovalGate] = None,
        auditor: Optional[AuditLogger] = None,
        auto_approve_categories: Optional[Set[str]] = None,
    ):
        self._registry = registry
        self.rag = rag or default_rag_pipeline
        self.gate = gate or default_approval_gate
        self.auditor = auditor or default_audit_logger
        if auto_approve_categories is not None:
            self.auto_approve_categories: Optional[Set[str]] = auto_approve_categories
        else:
            raw_auto = os.environ.get("MCP_AUTO_APPROVE_CATEGORIES", "").strip()
            self.auto_approve_categories = (
                {c.strip() for c in raw_auto.split(",") if c.strip()} if raw_auto else None
            )

    @property
    def registry(self) -> ToolRegistry:
        if self._registry is None:
            self._registry = build_default_registry()
        return self._registry

    def _exposed_tools(self) -> List[Any]:
        tools: List[Any] = []
        for name in self.registry.list_available():
            if name == "mcp":
                # Avoid exposing self-client wrapper recursively over MCP
                continue
            tools.append(self.registry.get(name))
        return tools

    def list_tools(self) -> List[Dict[str, Any]]:
        return [base_tool_to_mcp_schema(t) for t in self._exposed_tools()]

    def call_tool(self, name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        if name == "mcp":
            return {
                "content": [{"type": "text", "text": "Recursive 'mcp' call is disabled on MCP server."}],
                "isError": True,
            }
        try:
            tool = self.registry.get(name)
        except KeyError:
            raise KeyError(f"Unknown MCP tool '{name}'.")

        run_id = "mcp_server"
        try:
            self.gate.check_or_request(
                run_id=run_id,
                tool_name=name,
                args=arguments,
                auto_approve_categories=self.auto_approve_categories,
            )
            self.auditor.log(
                run_id,
                {"type": "mcp_server_tool_call", "tool": name, "args": arguments},
                actor="mcp_client",
            )
            result = tool.run(arguments or {})
            return {
                "content": [{"type": "text", "text": json.dumps(result, indent=2, default=str)}],
                "structuredContent": result,
                "isError": False,
            }
        except (ApprovalRequiredError, SandboxViolationError) as sec_err:
            self.auditor.log(
                run_id,
                {"type": "mcp_server_blocked", "tool": name, "error": str(sec_err)},
                actor="mcp_client",
            )
            return {
                "content": [{"type": "text", "text": f"Blocked by AGEN-X governance: {sec_err}"}],
                "isError": True,
            }
        except Exception as exc:
            return {
                "content": [{"type": "text", "text": f"Tool error: {exc}"}],
                "isError": True,
            }

    def list_resources(self) -> List[Dict[str, Any]]:
        return [
            {
                "uri": "agenx://tools",
                "name": "AGEN-X Tool Catalog",
                "description": "Live schema catalog of registered AGEN-X tools.",
                "mimeType": "application/json",
            },
            {
                "uri": "agenx://rag/documents",
                "name": "AGEN-X Multimodal RAG Catalog",
                "description": "Documents, tables, code, and images indexed in Multimodal RAG.",
                "mimeType": "application/json",
            },
            {
                "uri": "agenx://audit/recent",
                "name": "AGEN-X Audit Trail",
                "description": "Recent SHA-256 hash-chained audit events and verification status.",
                "mimeType": "application/json",
            },
        ]

    def read_resource(self, uri: str) -> Dict[str, Any]:
        if uri == "agenx://tools":
            payload = self.list_tools()
        elif uri == "agenx://rag/documents":
            payload = {"stats": self.rag.get_stats(), "documents": self.rag.list_documents()}
        elif uri == "agenx://audit/recent":
            payload = {
                "integrity_ok": self.auditor.verify_integrity(),
                "entries": self.auditor.read_logs(limit=25),
            }
        else:
            raise KeyError(f"Unknown resource URI: {uri}")
        return {
            "contents": [
                {
                    "uri": uri,
                    "mimeType": "application/json",
                    "text": json.dumps(payload, indent=2, default=str),
                }
            ]
        }

    def handle_message(self, payload: Any) -> Optional[Dict[str, Any]]:
        if not isinstance(payload, dict) or payload.get("jsonrpc") != "2.0":
            req_id = payload.get("id") if isinstance(payload, dict) else None
            return make_error(req_id, INVALID_REQUEST, "Invalid JSON-RPC 2.0 request.")

        method = payload.get("method")
        req_id = payload.get("id")
        params = payload.get("params") or {}

        # Notifications do not produce a JSON-RPC response
        if req_id is None and isinstance(method, str) and method.startswith("notifications/"):
            return None

        if not isinstance(method, str):
            return make_error(req_id, INVALID_REQUEST, "Missing JSON-RPC 'method'.")

        try:
            if method == "initialize":
                client_proto = (params or {}).get("protocolVersion") or MCP_PROTOCOL_VERSION
                return make_response(
                    req_id,
                    {
                        "protocolVersion": client_proto
                        if client_proto in ("2024-11-05", "2025-03-26")
                        else MCP_PROTOCOL_VERSION,
                        "capabilities": {
                            "tools": {"listChanged": False},
                            "resources": {"subscribe": False, "listChanged": False},
                            "prompts": {"listChanged": False},
                        },
                        "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                    },
                )

            if method == "ping":
                return make_response(req_id, {})

            if method == "tools/list":
                return make_response(req_id, {"tools": self.list_tools()})

            if method == "tools/call":
                name = (params or {}).get("name")
                arguments = (params or {}).get("arguments") or {}
                if not name or not isinstance(arguments, dict):
                    return make_error(req_id, INVALID_PARAMS, "Missing 'name' or invalid 'arguments'.")
                try:
                    result = self.call_tool(str(name), arguments)
                    return make_response(req_id, result)
                except KeyError as ke:
                    return make_error(req_id, METHOD_NOT_FOUND, str(ke))

            if method == "resources/list":
                return make_response(req_id, {"resources": self.list_resources()})

            if method == "resources/read":
                uri = (params or {}).get("uri")
                if not uri:
                    return make_error(req_id, INVALID_PARAMS, "Missing 'uri'.")
                try:
                    return make_response(req_id, self.read_resource(str(uri)))
                except KeyError as ke:
                    return make_error(req_id, METHOD_NOT_FOUND, str(ke))

            if method == "prompts/list":
                return make_response(req_id, {"prompts": _PROMPTS})

            if method == "prompts/get":
                pname = (params or {}).get("name")
                pargs = (params or {}).get("arguments") or {}
                match = next((p for p in _PROMPTS if p["name"] == pname), None)
                if not match:
                    return make_error(req_id, METHOD_NOT_FOUND, f"Unknown prompt '{pname}'.")
                text = f"{match['description']}\nArguments: {json.dumps(pargs)}"
                return make_response(
                    req_id,
                    {
                        "description": match["description"],
                        "messages": [{"role": "user", "content": {"type": "text", "text": text}}],
                    },
                )

            return make_error(req_id, METHOD_NOT_FOUND, f"Method '{method}' not supported.")
        except Exception as exc:
            return make_error(req_id, INTERNAL_ERROR, f"Server error: {exc}")

    def handle_raw(self, raw_line: str) -> Optional[Dict[str, Any]]:
        try:
            payload = json.loads(raw_line)
        except json.JSONDecodeError as exc:
            return make_error(None, PARSE_ERROR, f"Parse error: {exc}")
        return self.handle_message(payload)


def create_mcp_server() -> AgenxMCPServer:
    return AgenxMCPServer()


def run_stdio(server: Optional[AgenxMCPServer] = None) -> None:
    """Runs newline-delimited JSON-RPC 2.0 MCP server loop on stdin/stdout."""
    srv = server or create_mcp_server()
    in_buf = sys.stdin.buffer
    out_buf = sys.stdout.buffer

    while True:
        raw_bytes = in_buf.readline()
        if not raw_bytes:
            break
        line = raw_bytes.decode("utf-8", errors="replace").strip()
        if not line:
            continue
        response = srv.handle_raw(line)
        if response is not None:
            out_buf.write((json.dumps(response) + "\n").encode("utf-8"))
            out_buf.flush()


if __name__ == "__main__":
    run_stdio()

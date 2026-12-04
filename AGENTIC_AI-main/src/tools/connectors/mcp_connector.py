"""
MCP Client Tool Connector registered in ToolRegistry as 'mcp'.

Allows agents and workflows to list configured MCP servers, discover tools &
resources, invoke remote/local MCP tools, and read MCP resources cleanly.
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from src.mcp.client import MCPManager, mcp_manager
from src.tools.base_tool import BaseTool, ToolSchema


class MCPConnector(BaseTool):
    name = "mcp"
    schema = ToolSchema(
        input_fields=[
            "operation",
            "server_id",
            "tool_name",
            "arguments",
            "uri",
        ],
        output_fields=[
            "status",
            "servers",
            "tools",
            "resources",
            "result",
            "confirmation",
        ],
    )

    def __init__(self, manager: Optional[MCPManager] = None):
        self.manager = manager or mcp_manager

    def run(self, args: Dict[str, Any]) -> Dict[str, Any]:
        op = str(args.get("operation") or "list_tools").strip().lower()

        if op == "list_servers":
            servers = self.manager.list_servers()
            return {
                "status": "ok",
                "servers": servers,
                "confirmation": f"Found {len(servers)} configured MCP server(s).",
            }

        if op in ("list_tools", "tools"):
            tools = self.manager.list_all_discovered_tools()
            return {
                "status": "ok",
                "tools": tools,
                "confirmation": f"Discovered {len(tools)} enabled MCP tool(s).",
            }

        if op == "discover":
            server_id = str(args.get("server_id") or "").strip()
            if not server_id:
                raise ValueError("'server_id' is required for discover.")
            cfg = self.manager.discover_server(server_id)
            return {
                "status": "ok",
                "tools": cfg.discovered_tools,
                "resources": cfg.discovered_resources,
                "confirmation": f"Discovered {len(cfg.discovered_tools)} tool(s) on '{cfg.name}'.",
            }

        if op in ("call", "call_tool"):
            server_id = str(args.get("server_id") or "").strip()
            tool_name = str(args.get("tool_name") or "").strip()
            if not server_id or not tool_name:
                raise ValueError("'server_id' and 'tool_name' are required for call_tool.")
            result = self.manager.call_tool(
                server_id=server_id,
                tool_name=tool_name,
                arguments=dict(args.get("arguments") or {}),
            )
            return {
                "status": "error" if result.get("isError") else "ok",
                "result": result,
                "confirmation": f"Called MCP tool '{tool_name}' on server '{server_id}'.",
            }

        if op == "read_resource":
            server_id = str(args.get("server_id") or "").strip()
            uri = str(args.get("uri") or "").strip()
            if not server_id or not uri:
                raise ValueError("'server_id' and 'uri' are required for read_resource.")
            res = self.manager.read_resource(server_id=server_id, uri=uri)
            return {
                "status": "ok",
                "result": res,
                "confirmation": f"Read MCP resource '{uri}'.",
            }

        raise ValueError(f"Unsupported mcp operation: '{op}'")

"""Model Context Protocol (MCP) Client & Server package for AGEN-X."""
from __future__ import annotations

from src.mcp.client import MCPError, MCPManager, MCPServerConfig, mcp_manager
from src.mcp.protocol import JSONRPC_VERSION, MCP_PROTOCOL_VERSION
from src.mcp.server import AgenxMCPServer, create_mcp_server

__all__ = [
    "AgenxMCPServer",
    "JSONRPC_VERSION",
    "MCP_PROTOCOL_VERSION",
    "MCPError",
    "MCPManager",
    "MCPServerConfig",
    "create_mcp_server",
    "mcp_manager",
]

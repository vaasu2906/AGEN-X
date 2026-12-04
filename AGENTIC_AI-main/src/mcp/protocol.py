"""
MCP JSON-RPC 2.0 Protocol Helpers & Schema Converters.
Compatible with MCP specification versions 2024-11-05 and 2025-03-26.
"""
from __future__ import annotations

from typing import Any, Dict, Optional

JSONRPC_VERSION = "2.0"
MCP_PROTOCOL_VERSION = "2024-11-05"
SERVER_NAME = "agenx-mcp-server"
SERVER_VERSION = "1.0.0"

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603


def make_request(req_id: Any, method: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    payload: Dict[str, Any] = {"jsonrpc": JSONRPC_VERSION, "id": req_id, "method": method}
    if params is not None:
        payload["params"] = params
    return payload


def make_notification(method: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    payload: Dict[str, Any] = {"jsonrpc": JSONRPC_VERSION, "method": method}
    if params is not None:
        payload["params"] = params
    return payload


def make_response(req_id: Any, result: Any) -> Dict[str, Any]:
    return {"jsonrpc": JSONRPC_VERSION, "id": req_id, "result": result}


def make_error(req_id: Any, code: int, message: str, data: Any = None) -> Dict[str, Any]:
    err: Dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": JSONRPC_VERSION, "id": req_id, "error": err}


def base_tool_to_mcp_schema(tool: Any) -> Dict[str, Any]:
    """Converts an AGEN-X BaseTool instance into an MCP Tool definition with JSON Schema."""
    input_fields = list(getattr(tool.schema, "input_fields", []) or [])
    output_fields = list(getattr(tool.schema, "output_fields", []) or [])
    props: Dict[str, Any] = {}
    for field_name in input_fields:
        props[field_name] = {
            "type": ["string", "number", "boolean", "object", "array"],
            "description": f"Input parameter '{field_name}' for {tool.name}.",
        }
    return {
        "name": tool.name,
        "description": (
            f"AGEN-X '{tool.name}' tool. Inputs: {', '.join(input_fields) or 'none'}. "
            f"Outputs: {', '.join(output_fields) or 'result dict'}."
        ),
        "inputSchema": {
            "type": "object",
            "properties": props,
            "additionalProperties": True,
        },
    }

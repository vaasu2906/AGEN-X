"""
MCP Client & Persistent Server Registry (`data/mcp_servers.json`).

Supports connecting to external (or built-in) MCP servers over:
- stdio      (subprocess spawning with shell=False and UTF-8 JSON-RPC 2.0 pipes)
- http       (JSON-RPC 2.0 / Streamable HTTP & SSE over POST requests)

Secrets and bearer tokens are NEVER stored on disk in data/mcp_servers.json;
only env variable names (`env_vars`, `header_env_map`) are persisted, or
session-only runtime headers held strictly in process memory.
"""
from __future__ import annotations

import datetime
import json
import os
import re
import subprocess
import sys
import threading
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

import requests

from src.mcp.protocol import MCP_PROTOCOL_VERSION, make_notification, make_request

DATA_DIR = Path(__file__).resolve().parents[2] / "data"
DEFAULT_MCP_SERVERS_PATH = DATA_DIR / "mcp_servers.json"

_RUNTIME_MCP_HEADERS: Dict[str, Dict[str, str]] = {}
_UNSAFE_CMD_CHARS = re.compile(r"[;&|`$><]")


def _iso_now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


class MCPError(RuntimeError):
    """Raised when an MCP transport, handshake, or tool call fails."""


@dataclass
class MCPServerConfig:
    server_id: str
    name: str
    transport: str = "stdio"  # stdio | http
    command: str = ""
    args: List[str] = field(default_factory=list)
    env_vars: List[str] = field(default_factory=list)
    url: str = ""
    header_env_map: Dict[str, str] = field(default_factory=dict)
    enabled: bool = True
    description: str = ""
    discovered_tools: List[Dict[str, Any]] = field(default_factory=list)
    discovered_resources: List[Dict[str, Any]] = field(default_factory=list)
    last_probe: Optional[str] = None
    last_error: Optional[str] = None
    server_info: Optional[Dict[str, Any]] = None

    def to_public_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["has_runtime_headers"] = bool(_RUNTIME_MCP_HEADERS.get(self.server_id))
        return data


def validate_mcp_server_config(
    transport: str,
    command: str = "",
    url: str = "",
) -> None:
    t = (transport or "").strip().lower()
    if t not in ("stdio", "http"):
        raise ValueError(f"Unsupported MCP transport '{transport}'. Expected 'stdio' or 'http'.")
    if t == "stdio":
        if not (command or "").strip():
            raise ValueError("Stdio MCP server requires a non-empty 'command'.")
        if _UNSAFE_CMD_CHARS.search(command):
            raise ValueError("Command executable must not contain shell metacharacters.")
    else:
        parsed = urlparse((url or "").strip())
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ValueError("HTTP MCP server requires a valid http:// or https:// URL.")


def _parse_http_mcp_payload(resp: requests.Response) -> Dict[str, Any]:
    ctype = (resp.headers.get("Content-Type") or "").lower()
    if "text/event-stream" in ctype:
        last_obj: Optional[Dict[str, Any]] = None
        for line in resp.text.splitlines():
            line = line.strip()
            if not line.startswith("data:"):
                continue
            chunk = line[5:].strip()
            if not chunk or chunk == "[DONE]":
                continue
            try:
                last_obj = json.loads(chunk)
            except Exception:
                continue
        if last_obj is not None:
            return last_obj
        raise MCPError("Empty SSE response from HTTP MCP server.")
    return resp.json()


def _stdio_exchange(
    cfg: MCPServerConfig,
    operations: List[tuple[str, Optional[Dict[str, Any]]]],
    timeout: float = 20.0,
) -> List[Dict[str, Any]]:
    """Spawns a stdio MCP server, completes MCP initialize handshake, and runs operations."""
    env = dict(os.environ)
    for var_name in cfg.env_vars:
        if var_name in os.environ:
            env[var_name] = os.environ[var_name]

    cmd_list = [cfg.command, *list(cfg.args or [])]
    try:
        proc = subprocess.Popen(
            cmd_list,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            shell=False,
            env=env,
        )
    except OSError as exc:
        raise MCPError(f"Failed to start stdio MCP server '{cfg.name}': {exc}") from exc

    results: List[Dict[str, Any]] = []
    try:
        assert proc.stdin is not None and proc.stdout is not None
        messages = [
            make_request(
                1,
                "initialize",
                {
                    "protocolVersion": MCP_PROTOCOL_VERSION,
                    "capabilities": {"roots": {"listChanged": False}},
                    "clientInfo": {"name": "agenx-mcp-client", "version": "1.0.0"},
                },
            ),
            make_notification("notifications/initialized"),
        ]
        next_id = 2
        for method, params in operations:
            messages.append(make_request(next_id, method, params))
            next_id += 1

        payload_bytes = ("\n".join(json.dumps(m) for m in messages) + "\n").encode("utf-8")
        stdout_bytes, stderr_bytes = proc.communicate(input=payload_bytes, timeout=timeout)
        stderr_txt = (stderr_bytes or b"").decode("utf-8", errors="replace").strip()

        parsed_by_id: Dict[int, Dict[str, Any]] = {}
        for line in (stdout_bytes or b"").decode("utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line or not line.startswith("{"):
                continue
            try:
                obj = json.loads(line)
                if "id" in obj and obj["id"] is not None:
                    parsed_by_id[int(obj["id"])] = obj
            except Exception:
                continue

        init_resp = parsed_by_id.get(1)
        if not init_resp:
            raise MCPError(
                f"MCP stdio handshake returned no initialize response. {stderr_txt}".strip()
            )
        if "error" in init_resp:
            raise MCPError(f"MCP initialize error: {init_resp['error']}")

        results.append(init_resp.get("result") or {})
        for req_id in range(2, next_id):
            op_resp = parsed_by_id.get(req_id)
            if not op_resp:
                raise MCPError(f"Missing response for MCP request id={req_id}. {stderr_txt}".strip())
            if "error" in op_resp:
                raise MCPError(f"MCP error ({op_resp['error'].get('code')}): {op_resp['error'].get('message')}")
            results.append(op_resp.get("result") or {})
        return results
    except subprocess.TimeoutExpired as exc:
        proc.kill()
        raise MCPError(f"MCP stdio server '{cfg.name}' timed out after {timeout}s.") from exc
    finally:
        if proc.poll() is None:
            proc.kill()


def _http_exchange(
    cfg: MCPServerConfig,
    operations: List[tuple[str, Optional[Dict[str, Any]]]],
    timeout: float = 20.0,
) -> List[Dict[str, Any]]:
    """Performs MCP initialize + RPC calls against an HTTP JSON-RPC / Streamable HTTP MCP server."""
    headers: Dict[str, str] = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
    for hdr_name, env_var in (cfg.header_env_map or {}).items():
        val = os.environ.get(env_var)
        if val:
            headers[hdr_name] = val
    for k, v in (_RUNTIME_MCP_HEADERS.get(cfg.server_id) or {}).items():
        headers[k] = v

    results: List[Dict[str, Any]] = []
    # 1. initialize
    try:
        init_payload = make_request(
            1,
            "initialize",
            {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "agenx-mcp-client", "version": "1.0.0"},
            },
        )
        r_init = requests.post(cfg.url, headers=headers, json=init_payload, timeout=(2.0, timeout))
        r_init.raise_for_status()
        init_obj = _parse_http_mcp_payload(r_init)
        if "error" in init_obj:
            raise MCPError(f"MCP HTTP initialize error: {init_obj['error']}")
        results.append(init_obj.get("result") or {})

        session_hdr = r_init.headers.get("Mcp-Session-Id")
        if session_hdr:
            headers["Mcp-Session-Id"] = session_hdr

        for idx, (method, params) in enumerate(operations, start=2):
            r = requests.post(
                cfg.url,
                headers=headers,
                json=make_request(idx, method, params),
                timeout=(2.0, timeout),
            )
            r.raise_for_status()
            obj = _parse_http_mcp_payload(r)
            if "error" in obj:
                raise MCPError(f"MCP HTTP error: {obj['error'].get('message')}")
            results.append(obj.get("result") or {})
        return results
    except MCPError:
        raise
    except Exception as exc:
        raise MCPError(f"HTTP MCP transport error for '{cfg.name}': {exc}") from exc


class MCPManager:
    """Manages configured MCP servers, discovery cache, and live tool/resource invocation."""

    def __init__(self, store_path: Path | str = DEFAULT_MCP_SERVERS_PATH):
        self.store_path = Path(store_path)
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._servers: Dict[str, MCPServerConfig] = {}
        self._load()

    def _load(self) -> None:
        if not self.store_path.exists():
            return
        try:
            raw = json.loads(self.store_path.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                known = {f.name for f in MCPServerConfig.__dataclass_fields__.values()}  # type: ignore[attr-defined]
                for item in raw:
                    if isinstance(item, dict) and item.get("server_id"):
                        cfg = MCPServerConfig(**{k: v for k, v in item.items() if k in known})
                        self._servers[cfg.server_id] = cfg
        except Exception:
            self._servers = {}

    def _save(self) -> None:
        payload = [asdict(s) for s in self._servers.values()]
        tmp = self.store_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        tmp.replace(self.store_path)

    def list_servers(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [s.to_public_dict() for s in self._servers.values()]

    def get_server(self, server_id: str) -> Optional[MCPServerConfig]:
        with self._lock:
            return self._servers.get(server_id)

    def add_server(
        self,
        name: str,
        transport: str = "stdio",
        command: str = "",
        args: Optional[List[str]] = None,
        env_vars: Optional[List[str]] = None,
        url: str = "",
        header_env_map: Optional[Dict[str, str]] = None,
        runtime_headers: Optional[Dict[str, str]] = None,
        description: str = "",
        enabled: bool = True,
        server_id: Optional[str] = None,
    ) -> MCPServerConfig:
        validate_mcp_server_config(transport=transport, command=command, url=url)
        clean_name = (name or "").strip()
        if not clean_name:
            raise ValueError("MCP server 'name' must not be empty.")
        sid = server_id or f"mcp_{uuid.uuid4().hex[:8]}"
        cfg = MCPServerConfig(
            server_id=sid,
            name=clean_name,
            transport=transport.strip().lower(),
            command=(command or "").strip(),
            args=list(args or []),
            env_vars=list(env_vars or []),
            url=(url or "").strip(),
            header_env_map=dict(header_env_map or {}),
            enabled=bool(enabled),
            description=(description or "").strip(),
        )
        if runtime_headers:
            _RUNTIME_MCP_HEADERS[sid] = dict(runtime_headers)
        with self._lock:
            self._servers[sid] = cfg
            self._save()
        return cfg

    def register_builtin_self_server(self) -> MCPServerConfig:
        """Registers or retrieves the built-in AGEN-X stdio MCP server preset."""
        existing = self.get_server("agenx_builtin_stdio")
        if existing:
            return existing
        return self.add_server(
            server_id="agenx_builtin_stdio",
            name="AGEN-X Built-in MCP Server (stdio)",
            transport="stdio",
            command=sys.executable,
            args=["-m", "src.mcp.server"],
            description="Built-in stdio MCP server exposing AGEN-X tools and Multimodal RAG resources.",
            enabled=True,
        )

    def update_server(self, server_id: str, patch: Dict[str, Any]) -> MCPServerConfig:
        with self._lock:
            cfg = self._servers.get(server_id)
            if not cfg:
                raise KeyError(f"MCP server '{server_id}' not found.")
            if "enabled" in patch and patch["enabled"] is not None:
                cfg.enabled = bool(patch["enabled"])
            if "name" in patch and patch["name"]:
                cfg.name = str(patch["name"]).strip()
            if "description" in patch and patch["description"] is not None:
                cfg.description = str(patch["description"]).strip()
            self._save()
            return cfg

    def delete_server(self, server_id: str) -> bool:
        _RUNTIME_MCP_HEADERS.pop(server_id, None)
        with self._lock:
            removed = self._servers.pop(server_id, None) is not None
            if removed:
                self._save()
            return removed

    def _run_operations(
        self,
        cfg: MCPServerConfig,
        operations: List[tuple[str, Optional[Dict[str, Any]]]],
        timeout: float = 20.0,
    ) -> List[Dict[str, Any]]:
        if not cfg.enabled:
            raise MCPError(f"MCP server '{cfg.name}' is disabled.")
        if cfg.transport == "stdio":
            return _stdio_exchange(cfg, operations, timeout=timeout)
        return _http_exchange(cfg, operations, timeout=timeout)

    def discover_server(self, server_id: str, timeout: float = 20.0) -> MCPServerConfig:
        cfg = self.get_server(server_id)
        if not cfg:
            raise KeyError(f"MCP server '{server_id}' not found.")
        try:
            responses = self._run_operations(
                cfg,
                [("tools/list", None), ("resources/list", None)],
                timeout=timeout,
            )
            init_res = responses[0]
            tools_res = responses[1] if len(responses) > 1 else {}
            res_res = responses[2] if len(responses) > 2 else {}
            with self._lock:
                cfg.server_info = init_res.get("serverInfo")
                cfg.discovered_tools = list(tools_res.get("tools") or [])
                cfg.discovered_resources = list(res_res.get("resources") or [])
                cfg.last_probe = _iso_now()
                cfg.last_error = None
                self._save()
            return cfg
        except Exception as exc:
            with self._lock:
                cfg.last_probe = _iso_now()
                cfg.last_error = str(exc)
                self._save()
            raise MCPError(str(exc)) from exc

    def list_all_discovered_tools(self) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        with self._lock:
            for s in self._servers.values():
                if not s.enabled:
                    continue
                for t in s.discovered_tools:
                    out.append(
                        {
                            "server_id": s.server_id,
                            "server_name": s.name,
                            "transport": s.transport,
                            "qualified_name": f"mcp:{s.server_id}:{t.get('name')}",
                            **t,
                        }
                    )
        return out

    def call_tool(
        self,
        server_id: str,
        tool_name: str,
        arguments: Optional[Dict[str, Any]] = None,
        timeout: float = 30.0,
    ) -> Dict[str, Any]:
        cfg = self.get_server(server_id)
        if not cfg:
            raise KeyError(f"MCP server '{server_id}' not found.")
        responses = self._run_operations(
            cfg,
            [("tools/call", {"name": tool_name, "arguments": arguments or {}})],
            timeout=timeout,
        )
        call_res = responses[1] if len(responses) > 1 else {}
        return {
            "server_id": server_id,
            "server_name": cfg.name,
            "tool": tool_name,
            **call_res,
        }

    def read_resource(self, server_id: str, uri: str, timeout: float = 20.0) -> Dict[str, Any]:
        cfg = self.get_server(server_id)
        if not cfg:
            raise KeyError(f"MCP server '{server_id}' not found.")
        responses = self._run_operations(
            cfg,
            [("resources/read", {"uri": uri})],
            timeout=timeout,
        )
        return responses[1] if len(responses) > 1 else {}


mcp_manager = MCPManager()

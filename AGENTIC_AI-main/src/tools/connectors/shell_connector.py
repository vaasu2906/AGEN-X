"""
Sandboxed Shell Execution Connector, registered under tool name "shell".

Executes commands strictly inside the configured sandbox workspace with
bounded timeouts, output truncation, and destructive-command guards.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any, Dict

from src.governance.approval_gate import SandboxViolationError, classify_action_risk
from src.tools.base_tool import BaseTool, ToolSchema

DATA_DIR = Path(__file__).resolve().parents[3] / "data"
DEFAULT_SANDBOX_ROOT = DATA_DIR / "sandboxes"


class ShellConnector(BaseTool):
    name = "shell"
    schema = ToolSchema(
        input_fields=["command", "workspace", "timeout_seconds"],
        output_fields=["exit_code", "stdout", "stderr", "timed_out", "confirmation"],
    )

    def __init__(self, sandbox_root: Path | str | None = None):
        env_root = os.environ.get("AGENTIC_SANDBOX_ROOT")
        self.default_root = Path(sandbox_root or env_root or DEFAULT_SANDBOX_ROOT).resolve()
        self.default_root.mkdir(parents=True, exist_ok=True)

    def _resolve_cwd(self, workspace: str | None) -> Path:
        base = self.default_root
        if not workspace:
            return base
        cand = Path(workspace)
        resolved = cand.resolve() if cand.is_absolute() else (base / cand).resolve()
        try:
            resolved.relative_to(base)
        except ValueError as exc:
            if resolved != base:
                raise SandboxViolationError(f"Shell workspace escapes sandbox: {workspace}") from exc
        resolved.mkdir(parents=True, exist_ok=True)
        return resolved

    def run(self, args: Dict[str, Any]) -> Dict[str, Any]:
        command = str(args.get("command") or "").strip()
        if not command:
            raise ValueError("shell tool requires a non-empty 'command'.")

        # Always run static hazardous-command validation
        classify_action_risk("shell", {"command": command})

        cwd = self._resolve_cwd(args.get("workspace"))
        timeout = min(max(int(args.get("timeout_seconds") or 60), 1), 120)

        try:
            proc = subprocess.run(
                command,
                cwd=str(cwd),
                shell=True,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            stdout = (proc.stdout or "")[-8000:]
            stderr = (proc.stderr or "")[-8000:]
            return {
                "exit_code": proc.returncode,
                "stdout": stdout,
                "stderr": stderr,
                "timed_out": False,
                "confirmation": f"Command exited with code {proc.returncode}.",
            }
        except subprocess.TimeoutExpired as exc:
            return {
                "exit_code": -1,
                "stdout": (exc.stdout or "")[-4000:] if isinstance(exc.stdout, str) else "",
                "stderr": f"Command timed out after {timeout}s.",
                "timed_out": True,
                "confirmation": f"Command timed out after {timeout}s.",
            }

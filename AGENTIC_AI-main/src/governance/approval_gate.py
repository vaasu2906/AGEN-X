"""
Permission model & Human-in-the-Loop ApprovalGate for destructive or external actions.

Gated action categories:
- delete_file / delete_data
- force_push
- send_email
- spend_money
- shell_destructive
- git_push_upstream
"""
from __future__ import annotations

import re
import threading
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, Optional, Set

from src.observability.audit_logger import audit_logger

DESTRUCTIVE_CATEGORIES: Set[str] = {
    "delete_file",
    "delete_data",
    "force_push",
    "send_email",
    "spend_money",
    "shell_destructive",
    "git_push_upstream",
}

_DESTRUCTIVE_SHELL_PATTERNS = [
    re.compile(r"\brm\s+-[a-zA-Z]*r[a-zA-Z]*f", re.IGNORECASE),
    re.compile(r"\bgit\s+push\s+.*(?:--force|-f)\b", re.IGNORECASE),
    re.compile(r"\bdrop\s+(?:table|database)\b", re.IGNORECASE),
    re.compile(r"\b(?:format|mkfs|shutdown|reboot)\b", re.IGNORECASE),
    re.compile(r"\bRemove-Item\b.*-Recurse.*-Force", re.IGNORECASE),
    re.compile(r"\bdel\s+/[fqs]", re.IGNORECASE),
]

_HARD_BLOCKED_PATTERNS = [
    re.compile(r"rm\s+-rf\s+[/~\\]", re.IGNORECASE),
    re.compile(r":\(\)\s*\{\s*:\|:&\s*\};:", re.IGNORECASE),
    re.compile(r"\b(?:mkfs|shutdown|reboot|halt)\b", re.IGNORECASE),
]


class SandboxViolationError(PermissionError):
    """Raised when a tool attempts to escape the sandbox or run a forbidden operation."""


class ApprovalRequiredError(RuntimeError):
    """Raised when an action requires explicit human permission before executing."""

    def __init__(self, approval_request: "ApprovalRequest"):
        self.approval_request = approval_request
        super().__init__(
            f"Human approval required for '{approval_request.category}': {approval_request.reason}"
        )


@dataclass
class ApprovalRequest:
    id: str
    run_id: str
    category: str
    reason: str
    tool_name: str
    args: Dict[str, Any] = field(default_factory=dict)
    status: str = "pending"  # pending | approved | rejected

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def classify_action_risk(tool_name: str, args: Dict[str, Any]) -> Optional[str]:
    """Returns a destructive/external action category if the tool call needs gating."""
    if tool_name == "email":
        return "send_email"

    if tool_name == "filesystem":
        op = str(args.get("operation") or "").lower()
        if op in ("delete", "delete_file", "rmdir"):
            return "delete_file"

    if tool_name == "database":
        sql = str(args.get("sql") or "").lower()
        if re.search(r"\b(delete|drop|truncate)\b", sql):
            return "delete_data"

    if tool_name == "shell":
        cmd = str(args.get("command") or "")
        for pat in _HARD_BLOCKED_PATTERNS:
            if pat.search(cmd):
                raise SandboxViolationError(f"Blocked hazardous shell command: {cmd[:120]}")
        for pat in _DESTRUCTIVE_SHELL_PATTERNS:
            if pat.search(cmd):
                return "force_push" if "push" in cmd.lower() else "shell_destructive"

    if tool_name == "github":
        action = str(args.get("action") or "").lower()
        if action in ("force_push", "push_upstream"):
            return "force_push"

    if tool_name == "mcp":
        op = str(args.get("operation") or "").lower()
        if op in ("call", "call_tool"):
            remote_tool = str(args.get("tool_name") or "").lower()
            remote_args = args.get("arguments") or {}
            if "email" in remote_tool or "mail" in remote_tool:
                return "send_email"
            if any(k in remote_tool for k in ("delete_file", "remove_file", "rmdir")):
                return "delete_file"
            if any(k in remote_tool for k in ("delete", "drop", "truncate")):
                return "delete_data"
            if "force_push" in remote_tool:
                return "force_push"
            if isinstance(remote_args, dict) and any(
                k in str(remote_args).lower()
                for k in ("payment", "charge_card", "purchase", "billing_charge")
            ):
                return "spend_money"

    if tool_name == "railway":
        op = str(args.get("operation") or "").lower()
        if op == "authorize_payment" and bool(args.get("approved", True)):
            return "spend_money"

    if any(k in str(args).lower() for k in ("payment", "charge_card", "purchase", "billing_charge")):
        return "spend_money"

    return None


class ApprovalGate:
    """Evaluates permission policies and stores pending/resolved HITL approvals."""

    def __init__(self, gated_categories: Optional[Set[str]] = None):
        self.gated_categories: Set[str] = (
            set(gated_categories) if gated_categories is not None else set(DESTRUCTIVE_CATEGORIES)
        )
        self._lock = threading.Lock()
        self._requests: Dict[str, ApprovalRequest] = {}
        self._preapproved_keys: Set[str] = set()

    @staticmethod
    def _action_key(run_id: str, tool_name: str, category: str) -> str:
        return f"{run_id}:{tool_name}:{category}"

    def check_or_request(
        self,
        run_id: str,
        tool_name: str,
        args: Dict[str, Any],
        auto_approve_categories: Optional[Set[str]] = None,
    ) -> Optional[ApprovalRequest]:
        """Checks if tool call requires approval; returns None if allowed, else raises ApprovalRequiredError."""
        category = classify_action_risk(tool_name, args)
        if not category:
            return None

        if auto_approve_categories and category in auto_approve_categories:
            audit_logger.log(
                run_id,
                {"type": "permission_auto_approved", "category": category, "tool": tool_name},
                actor="governance",
            )
            return None

        if category not in self.gated_categories:
            return None

        key = self._action_key(run_id, tool_name, category)
        with self._lock:
            if key in self._preapproved_keys:
                self._preapproved_keys.discard(key)
                audit_logger.log(
                    run_id,
                    {"type": "permission_granted", "category": category, "tool": tool_name},
                    actor="human",
                )
                return None

            req = ApprovalRequest(
                id=f"apr_{uuid.uuid4().hex[:8]}",
                run_id=run_id,
                category=category,
                reason=f"Tool '{tool_name}' requested '{category}' action.",
                tool_name=tool_name,
                args=dict(args),
            )
            self._requests[req.id] = req

        audit_logger.log(
            run_id,
            {"type": "permission_requested", "approval_id": req.id, "category": category, "tool": tool_name},
            actor="governance",
        )
        raise ApprovalRequiredError(req)

    def resolve(self, approval_id: str, approved: bool) -> ApprovalRequest:
        with self._lock:
            req = self._requests.get(approval_id)
            if not req:
                raise KeyError(f"Approval request '{approval_id}' not found.")
            req.status = "approved" if approved else "rejected"
            if approved:
                self._preapproved_keys.add(self._action_key(req.run_id, req.tool_name, req.category))

        audit_logger.log(
            req.run_id,
            {"type": "permission_decision", "approval_id": approval_id, "approved": approved, "category": req.category},
            actor="human",
        )
        return req

    def get(self, approval_id: str) -> Optional[ApprovalRequest]:
        return self._requests.get(approval_id)


approval_gate = ApprovalGate()

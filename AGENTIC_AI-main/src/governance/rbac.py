"""
Role-Based Access Control policy for routes and tools.
"""
from __future__ import annotations

from typing import Dict, Optional, Set

ROLE_PERMISSIONS: Dict[str, Set[str]] = {
    "admin": {"*"},
    "operator": {
        "workflow:run",
        "agent:run",
        "tool:filesystem",
        "tool:shell",
        "tool:web_search",
        "tool:github",
        "tool:email",
        "tool:database",
        "tool:crm",
        "tool:spreadsheet",
        "swe:run",
        "automations:manage",
    },
    "user": {
        "workflow:run",
        "agent:run",
        "tool:web_search",
        "tool:email",
    },
}


class RBACPolicy:
    def check(self, user: Optional[Dict[str, str]], action: str) -> bool:
        role = str((user or {}).get("role") or "user").lower()
        allowed = ROLE_PERMISSIONS.get(role, set())
        return "*" in allowed or action in allowed


rbac_policy = RBACPolicy()

"""
Persistent per-user activity tracker for the Admin Users & Activity panel.

Records user actions (sign-ins, workflow runs, email drafts/approvals/sends,
autonomous agent turns, RAG ingests/queries, railway bookings, SWE runs) so
admins can inspect active users and live actions across the workspace.
"""
from __future__ import annotations

import datetime
import json
import threading
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

DATA_DIR = Path(__file__).resolve().parents[2] / "data"
DEFAULT_ACTIVITY_PATH = DATA_DIR / "user_activity.json"


def _iso_now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


class UserActivityStore:
    """Thread-safe JSON-backed activity log indexed across users."""

    def __init__(
        self,
        store_path: Path | str = DEFAULT_ACTIVITY_PATH,
        max_events: int = 2000,
    ):
        self.store_path = Path(store_path)
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        self.max_events = max_events
        self._lock = threading.Lock()
        self._events: List[Dict[str, Any]] = []
        self._load()

    def _load(self) -> None:
        if not self.store_path.exists():
            return
        try:
            raw = json.loads(self.store_path.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                self._events = raw[-self.max_events :]
        except Exception:
            self._events = []

    def _save(self) -> None:
        tmp = self.store_path.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self._events[-self.max_events :], f, indent=2)
        tmp.replace(self.store_path)

    def record(
        self,
        user: Optional[Dict[str, Any]],
        action: str,
        summary: str,
        status: str = "completed",
        details: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Records a user activity event. Safe when user is anonymous."""
        u = user or {}
        email = str(u.get("email") or "anonymous@local").strip().lower()
        name = str(u.get("name") or email.split("@")[0]).strip()[:80]
        role = str(u.get("role") or "operator").strip().lower()
        event = {
            "id": f"act_{uuid.uuid4().hex[:10]}",
            "timestamp": _iso_now(),
            "user_email": email,
            "user_name": name,
            "user_role": role,
            "action": str(action or "activity").strip()[:64],
            "summary": str(summary or "").strip()[:320],
            "status": str(status or "completed").strip()[:32],
            "details": dict(details or {}),
        }
        with self._lock:
            self._load()
            self._events.append(event)
            if len(self._events) > self.max_events:
                self._events = self._events[-self.max_events :]
            self._save()
        return event

    def list_events(
        self,
        user_email: Optional[str] = None,
        limit: int = 100,
    ) -> List[Dict[str, Any]]:
        """Returns activity events newest-first, optionally filtered by user_email."""
        with self._lock:
            self._load()
            items = list(self._events)
        if user_email and user_email.strip():
            target = user_email.strip().lower()
            items = [e for e in items if str(e.get("user_email") or "").lower() == target]
        items.reverse()
        return items[: max(1, min(limit, 500))]

    def summarize_users(
        self, registered_users: Optional[List[Dict[str, Any]]] = None
    ) -> List[Dict[str, Any]]:
        """Aggregates all registered and active users with their latest activity & stats."""
        with self._lock:
            self._load()
            events = list(self._events)

        by_email: Dict[str, Dict[str, Any]] = {}
        for u in registered_users or []:
            email = str(u.get("email") or "").strip().lower()
            if not email:
                continue
            by_email[email] = {
                "email": email,
                "name": u.get("name") or email.split("@")[0],
                "role": u.get("role", "operator"),
                "avatar": u.get("avatar") or (email[0].upper()),
                "auth_provider": u.get("auth_provider", "password"),
                "created_at": u.get("created_at"),
                "last_login_at": u.get("last_login_at"),
                "has_github_token": bool(u.get("has_github_token", False)),
                "last_active_at": None,
                "current_activity": None,
                "status": "idle",
                "stats": {
                    "total_actions": 0,
                    "workflows": 0,
                    "emails": 0,
                    "agent_chats": 0,
                    "logins": 0,
                },
                "recent_activities": [],
            }

        now = datetime.datetime.now(datetime.timezone.utc)
        for ev in events:
            email = str(ev.get("user_email") or "").strip().lower()
            if not email:
                continue
            entry = by_email.setdefault(
                email,
                {
                    "email": email,
                    "name": ev.get("user_name") or email.split("@")[0],
                    "role": ev.get("user_role") or "operator",
                    "avatar": (str(ev.get("user_name") or email)[0].upper()),
                    "auth_provider": "password",
                    "created_at": None,
                    "last_login_at": None,
                    "last_active_at": None,
                    "current_activity": None,
                    "status": "idle",
                    "stats": {
                        "total_actions": 0,
                        "workflows": 0,
                        "emails": 0,
                        "agent_chats": 0,
                        "logins": 0,
                    },
                    "recent_activities": [],
                },
            )
            stats = entry["stats"]
            stats["total_actions"] += 1
            act = str(ev.get("action") or "").lower()
            if "workflow" in act:
                stats["workflows"] += 1
            elif "email" in act:
                stats["emails"] += 1
            elif "agent" in act:
                stats["agent_chats"] += 1
            elif "login" in act or "signup" in act:
                stats["logins"] += 1

            entry["last_active_at"] = ev.get("timestamp")
            entry["current_activity"] = {
                "action": ev.get("action"),
                "summary": ev.get("summary"),
                "status": ev.get("status"),
                "timestamp": ev.get("timestamp"),
            }
            entry["recent_activities"].insert(0, ev)
            entry["recent_activities"] = entry["recent_activities"][:10]

        for entry in by_email.values():
            ts = entry.get("last_active_at")
            if ts:
                try:
                    dt = datetime.datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
                    age_sec = (now - dt).total_seconds()
                    cur_status = str((entry.get("current_activity") or {}).get("status") or "")
                    if cur_status in ("running", "awaiting_approval") or age_sec <= 900:
                        entry["status"] = "active"
                except Exception:
                    pass

        users_list = list(by_email.values())
        users_list.sort(
            key=lambda item: (item.get("last_active_at") or "", item.get("email") or ""),
            reverse=True,
        )
        return users_list


activity_store = UserActivityStore()

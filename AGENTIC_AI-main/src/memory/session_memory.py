"""
SessionMemory — holds multi-turn conversation history and session workspace state
with JSON persistence (and optional Redis backend when configured).
"""
from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

DATA_DIR = Path(__file__).resolve().parents[2] / "data"
DEFAULT_MEMORY_PATH = DATA_DIR / "session_memory.json"


class SessionMemory:
    def __init__(
        self,
        redis_url: str | None = None,
        store_path: Path | str = DEFAULT_MEMORY_PATH,
    ):
        self.redis_url = redis_url
        self.store_path = Path(store_path)
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._sessions: Dict[str, Dict[str, Any]] = {}
        self._load()

    def _load(self) -> None:
        if not self.store_path.exists():
            return
        try:
            data = json.loads(self.store_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                self._sessions = data
        except Exception:
            self._sessions = {}

    def _save(self) -> None:
        tmp = self.store_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._sessions, indent=2), encoding="utf-8")
        tmp.replace(self.store_path)

    def append_message(self, session_id: str, role: str, content: str) -> None:
        with self._lock:
            sess = self._sessions.setdefault(session_id, {"messages": [], "meta": {}})
            sess["messages"].append({"role": role, "content": content})
            self._save()

    def get_messages(self, session_id: str, limit: int = 40) -> List[Dict[str, str]]:
        with self._lock:
            sess = self._sessions.get(session_id) or {}
            return list(sess.get("messages", []))[-limit:]

    def set_meta(self, session_id: str, key: str, value: Any) -> None:
        with self._lock:
            sess = self._sessions.setdefault(session_id, {"messages": [], "meta": {}})
            sess["meta"][key] = value
            self._save()

    def get_meta(self, session_id: str, key: str, default: Any = None) -> Any:
        with self._lock:
            sess = self._sessions.get(session_id) or {}
            return (sess.get("meta") or {}).get(key, default)


session_memory = SessionMemory()

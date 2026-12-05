"""
RunState and checkpoint persistence models backed by JSON on disk so pending
email approvals and workflow runs survive server restarts / --reload.
"""
from __future__ import annotations

import json
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.orchestrator.graph import TaskGraph

DATA_DIR = Path(__file__).resolve().parents[2] / "data"
DEFAULT_RUNS_PATH = DATA_DIR / "workflow_runs.json"


@dataclass
class VerificationResult:
    passed: bool
    issues: List[str] = field(default_factory=list)


@dataclass
class RunState:
    """Everything needed to resume a workflow run from where it left off."""
    run_id: str
    goal: str
    graph: TaskGraph
    replan_attempts: int = 0
    log: List[str] = field(default_factory=list)
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    verification: Optional[VerificationResult] = None
    awaiting_approval: bool = False
    pending_approval: Optional[Dict[str, Any]] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "run_id": self.run_id,
            "goal": self.goal,
            "graph": self.graph.to_full_dict(),
            "replan_attempts": self.replan_attempts,
            "log": list(self.log),
            "created_at": self.created_at.isoformat(),
            "verification": (
                {
                    "passed": self.verification.passed,
                    "issues": list(self.verification.issues),
                }
                if self.verification is not None
                else None
            ),
            "awaiting_approval": self.awaiting_approval,
            "pending_approval": self.pending_approval,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "RunState":
        raw_created = data.get("created_at")
        try:
            created_at = (
                datetime.fromisoformat(str(raw_created).replace("Z", "+00:00"))
                if raw_created
                else datetime.now(timezone.utc)
            )
        except Exception:
            created_at = datetime.now(timezone.utc)

        raw_ver = data.get("verification")
        verification = (
            VerificationResult(
                passed=bool(raw_ver.get("passed")),
                issues=list(raw_ver.get("issues") or []),
            )
            if isinstance(raw_ver, dict)
            else None
        )
        return cls(
            run_id=str(data["run_id"]),
            goal=str(data.get("goal") or ""),
            graph=TaskGraph.from_full_dict(data["graph"]),
            replan_attempts=int(data.get("replan_attempts", 0)),
            log=list(data.get("log") or []),
            created_at=created_at,
            verification=verification,
            awaiting_approval=bool(data.get("awaiting_approval", False)),
            pending_approval=data.get("pending_approval"),
        )


class RunStateStore:
    """Thread-safe JSON-persisted RunState store."""

    def __init__(
        self,
        store_path: Optional[Path | str] = DEFAULT_RUNS_PATH,
        max_runs: int = 200,
    ):
        self.store_path = Path(store_path) if store_path is not None else None
        self.max_runs = max_runs
        self._lock = threading.Lock()
        self._runs: dict[str, RunState] = {}
        self._load()

    def _load(self) -> None:
        if not self.store_path or not self.store_path.exists():
            return
        try:
            raw = json.loads(self.store_path.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                for item in raw[-self.max_runs :]:
                    state = RunState.from_dict(item)
                    self._runs[state.run_id] = state
        except Exception:
            self._runs = {}

    def _save_to_disk(self) -> None:
        if not self.store_path:
            return
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        items = [s.to_dict() for s in list(self._runs.values())[-self.max_runs :]]
        tmp = self.store_path.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(items, f, indent=2, default=str)
        tmp.replace(self.store_path)

    def save(self, state: RunState) -> None:
        with self._lock:
            self._runs[state.run_id] = state
            self._save_to_disk()

    def load(self, run_id: str) -> Optional[RunState]:
        with self._lock:
            state = self._runs.get(run_id)
            if state is not None:
                return state
            self._load()
            return self._runs.get(run_id)

    def list_run_ids(self) -> List[str]:
        with self._lock:
            if not self._runs:
                self._load()
            return list(self._runs.keys())

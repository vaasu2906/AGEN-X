"""
Append-only, hash-chained AuditLogger for traceable autonomous agent execution.

Every agent plan, tool call, permission request, file write, shell command,
email send, and GitHub operation is recorded to `data/audit_log.jsonl` with
SHA-256 hash chaining (`prev_hash` -> `entry_hash`) so logs are tamper-evident.
"""
from __future__ import annotations

import datetime
import hashlib
import json
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

DATA_DIR = Path(__file__).resolve().parents[2] / "data"
DEFAULT_AUDIT_LOG_PATH = DATA_DIR / "audit_log.jsonl"

GENESIS_HASH = "0" * 64


class AuditLogger:
    def __init__(self, log_path: Path | str = DEFAULT_AUDIT_LOG_PATH):
        self.log_path = Path(log_path)
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def _last_hash(self) -> str:
        if not self.log_path.exists():
            return GENESIS_HASH
        last_line = ""
        with open(self.log_path, "r", encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    last_line = line.strip()
        if not last_line:
            return GENESIS_HASH
        try:
            return json.loads(last_line).get("entry_hash", GENESIS_HASH)
        except Exception:
            return GENESIS_HASH

    @staticmethod
    def _compute_hash(payload: Dict[str, Any]) -> str:
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def log(
        self,
        run_id: str,
        event: Dict[str, Any],
        actor: str = "agent",
    ) -> Dict[str, Any]:
        with self._lock:
            prev_hash = self._last_hash()
            base_record = {
                "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                "run_id": run_id,
                "actor": actor,
                "event": event,
                "prev_hash": prev_hash,
            }
            entry_hash = self._compute_hash(base_record)
            record = {**base_record, "entry_hash": entry_hash}
            with open(self.log_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(record, default=str) + "\n")
            return record

    def read_logs(
        self, run_id: Optional[str] = None, limit: int = 200
    ) -> List[Dict[str, Any]]:
        if not self.log_path.exists():
            return []
        entries: List[Dict[str, Any]] = []
        with open(self.log_path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    item = json.loads(line)
                    if run_id is None or item.get("run_id") == run_id:
                        entries.append(item)
                except Exception:
                    continue
        entries.reverse()
        return entries[:limit]

    def verify_integrity(self) -> bool:
        if not self.log_path.exists():
            return True
        expected_prev = GENESIS_HASH
        with open(self.log_path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                record = json.loads(line)
                if record.get("prev_hash") != expected_prev:
                    return False
                recorded_hash = record.get("entry_hash")
                base = {k: v for k, v in record.items() if k != "entry_hash"}
                if self._compute_hash(base) != recorded_hash:
                    return False
                expected_prev = recorded_hash
        return True


audit_logger = AuditLogger()

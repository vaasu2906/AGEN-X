"""
Token usage and estimated cost tracker per run_id.
"""
from __future__ import annotations

import threading
from typing import Any, Dict

# Approximate USD per 1M tokens for hosted models; local models cost $0.00
MODEL_RATES_PER_1M: Dict[str, tuple[float, float]] = {
    "claude-sonnet-4-6": (3.0, 15.0),
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4o": (2.50, 10.0),
}


class CostMeter:
    def __init__(self):
        self._lock = threading.Lock()
        self._by_run: Dict[str, Dict[str, Any]] = {}

    def record(
        self, run_id: str, model: str, input_tokens: int, output_tokens: int
    ) -> Dict[str, Any]:
        in_rate, out_rate = MODEL_RATES_PER_1M.get(model, (0.0, 0.0))
        cost = (input_tokens * in_rate + output_tokens * out_rate) / 1_000_000.0
        with self._lock:
            entry = self._by_run.setdefault(
                run_id,
                {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0, "cost_usd": 0.0, "models": []},
            )
            entry["input_tokens"] += int(input_tokens)
            entry["output_tokens"] += int(output_tokens)
            entry["total_tokens"] += int(input_tokens) + int(output_tokens)
            entry["cost_usd"] = round(entry["cost_usd"] + cost, 6)
            if model not in entry["models"]:
                entry["models"].append(model)
            return dict(entry)

    def get(self, run_id: str) -> Dict[str, Any]:
        with self._lock:
            return dict(
                self._by_run.get(
                    run_id,
                    {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0, "cost_usd": 0.0, "models": []},
                )
            )


cost_meter = CostMeter()

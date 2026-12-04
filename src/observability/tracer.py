"""
Lightweight span tracer recording execution timing trees per run.
"""
from __future__ import annotations

import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Dict, Iterator, List


@dataclass
class SpanRecord:
    name: str
    start_ts: float
    duration_ms: float = 0.0
    metadata: Dict[str, Any] = field(default_factory=dict)


_SPANS: List[SpanRecord] = []


@contextmanager
def start_span(name: str, metadata: Dict[str, Any] | None = None) -> Iterator[SpanRecord]:
    span = SpanRecord(name=name, start_ts=time.time(), metadata=dict(metadata or {}))
    t0 = time.perf_counter()
    try:
        yield span
    finally:
        span.duration_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        _SPANS.append(span)
        if len(_SPANS) > 500:
            del _SPANS[: len(_SPANS) - 500]


def recent_spans(limit: int = 50) -> List[Dict[str, Any]]:
    return [
        {"name": s.name, "duration_ms": s.duration_ms, "metadata": s.metadata}
        for s in _SPANS[-limit:]
    ]

"""
ExecutorAgent — runs a validated TaskGraph by dispatching each task to a
registered tool (see tools/registry.py) by `task.tool_name`.

Supports resolving simple upstream output placeholders in tool_args
(e.g. "{{gather_records.records[0].customer_email}}") so downstream tasks
can consume records discovered dynamically by prior steps.
"""
from __future__ import annotations

import re
from typing import Any, Callable, Dict, Optional, Set

from src.agents.base import BaseAgent
from src.orchestrator.graph import Task, TaskGraph, TaskStatus

# A tool function takes the task's tool_args and returns a result dict.
ToolFn = Callable[[Dict[str, Any]], Dict[str, Any]]

_TEMPLATE_PATTERN = re.compile(r"\{\{\s*([a-zA-Z0-9_.\[\]]+)\s*\}\}")


def _resolve_path(tasks_by_name: Dict[str, Task], expr: str) -> Any:
    """Resolves a dotted/indexed expression like 'gather_records.records[0].email'."""
    parts = re.split(r"\.|(?=\[)", expr)
    if not parts:
        return None
    task_name = parts[0]
    task = tasks_by_name.get(task_name)
    if task is None or task.result is None:
        return None
    current: Any = task.result
    for part in parts[1:]:
        if not part:
            continue
        if part.startswith("[") and part.endswith("]"):
            try:
                idx = int(part[1:-1])
                current = current[idx]
            except (ValueError, IndexError, KeyError, TypeError):
                return None
        elif isinstance(current, dict):
            current = current.get(part)
        else:
            current = getattr(current, part, None)
        if current is None:
            return None
    return current


def _resolve_args(value: Any, tasks_by_name: Dict[str, Task]) -> Any:
    if isinstance(value, dict):
        return {k: _resolve_args(v, tasks_by_name) for k, v in value.items()}
    if isinstance(value, list):
        return [_resolve_args(item, tasks_by_name) for item in value]
    if isinstance(value, str):
        full_match = _TEMPLATE_PATTERN.fullmatch(value.strip())
        if full_match:
            resolved = _resolve_path(tasks_by_name, full_match.group(1))
            return resolved if resolved is not None else ""
        return _TEMPLATE_PATTERN.sub(
            lambda m: str(_resolve_path(tasks_by_name, m.group(1)) or ""),
            value,
        )
    return value


class ExecutorAgent(BaseAgent):
    """Synchronous, single-process executor. Unknown tool names (e.g. the
    pure-reasoning "llm" steps a plan produces) fall back to a mock
    completion rather than failing the task."""

    name = "executor"

    def __init__(self, tools: Optional[Dict[str, ToolFn]] = None):
        self.tools: Dict[str, ToolFn] = tools or {}

    def register_tool(self, name: str, fn: ToolFn) -> None:
        self.tools[name] = fn

    def run(self, graph: TaskGraph, pause_on_tools: Optional[Set[str]] = None) -> TaskGraph:
        return self.run_graph(graph, pause_on_tools=pause_on_tools)

    def run_task(self, task: Task, resolved_args: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        task.attempts += 1
        tool = self.tools.get(task.tool_name or "")
        if tool is None:
            return {
                "mock": True,
                "note": f"No tool registered for '{task.tool_name}'; "
                f"simulated completion of '{task.name}'.",
            }
        args = resolved_args if resolved_args is not None else task.tool_args
        return tool(args)

    def run_graph(
        self, graph: TaskGraph, pause_on_tools: Optional[Set[str]] = None
    ) -> TaskGraph:
        graph.validate()
        tasks_by_name: Dict[str, Task] = {t.name: t for t in graph.tasks.values()}

        for task in graph.topological_order():
            if task.status == TaskStatus.SUCCEEDED:
                continue
            deps = [graph.get(d) for d in task.depends_on]
            if any(d.status == TaskStatus.FAILED for d in deps):
                task.status = TaskStatus.SKIPPED
                continue
            if any(d.status != TaskStatus.SUCCEEDED for d in deps):
                continue

            resolved_args = _resolve_args(task.tool_args, tasks_by_name)
            if isinstance(resolved_args, dict):
                task.tool_args = resolved_args

            if pause_on_tools and task.tool_name in pause_on_tools:
                task.status = TaskStatus.READY
                return graph

            task.status = TaskStatus.RUNNING
            try:
                task.result = self.run_task(task, resolved_args=resolved_args)
                task.status = TaskStatus.SUCCEEDED
            except Exception as e:  # noqa: BLE001
                task.error = str(e)
                task.status = TaskStatus.FAILED
        return graph

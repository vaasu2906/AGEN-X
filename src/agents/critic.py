"""
CriticAgent — checks each succeeded task's result against its
OutputContract and reports pass/fail with specific issues.

Deterministic checks (structural: are the required fields present) are
authoritative, exactly as the paper specifies: "Only if these pass does
an optional LLM judgement run for qualities that cannot be coded... its
verdict can only add concerns, never override a failed deterministic
check" (Section 3.9). That optional judge is wired in here as `concerns`
- informational only, routed through the gateway's "critic" role (Hermes
3) - and only runs when a gateway is explicitly supplied and reachable,
so CriticAgent() with no arguments behaves exactly as before.

`suggest_replan()` is the hook orchestrator/engine.py calls when
verification fails; turns verification issues into a targeted re-planning
prompt for the PlannerAgent.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, List, Optional

from src.agents.base import BaseAgent
from src.llm.client import LLMUnavailableError
from src.orchestrator.graph import Task, TaskGraph, TaskStatus

CRITIC_JUDGE_SYSTEM_PROMPT = """You are the Critic-judge role of an \
agentic workflow automation system. Deterministic checks on this task's \
output have already passed. Look only for residual quality concerns that \
cannot be checked by code (e.g. a summary that drifts from its source, \
an odd tone, an ambiguous instruction). If you see a genuine concern, \
state it in one short sentence. If there is nothing worth flagging, \
respond with exactly: none"""


@dataclass
class VerificationResult:
    passed: bool
    issues: List[str] = field(default_factory=list)
    # LLM-judge output only (Section 3.9) - never affects `passed`.
    concerns: List[str] = field(default_factory=list)


class CriticAgent(BaseAgent):
    """Contract-checking critic. Mock-executed tasks (reasoning-only steps
    with no registered tool, e.g. tool_name="llm") are treated as passing
    since there's no output contract a mock result could satisfy."""

    name = "critic"

    def __init__(self, llm_gateway: Optional[Any] = None):
        # Optional and off by default: deterministic checks alone are
        # enough to pass/fail a task. Pass ModelGateway(role="critic") to
        # additionally get non-binding LLM-judge concerns.
        self.llm_gateway = llm_gateway
        self._judge_unavailable = False

    def run(self, graph: TaskGraph) -> VerificationResult:
        return self.verify_graph(graph)

    def verify_task(self, task: Task) -> VerificationResult:
        if task.status != TaskStatus.SUCCEEDED:
            return VerificationResult(
                passed=False, issues=[f"Task '{task.name}' did not succeed."]
            )

        required = task.output_contract.required_fields
        result = task.result or {}
        missing = [f for f in required if f not in result]
        if result.get("mock"):
            return VerificationResult(passed=True, issues=[])
        if missing:
            return VerificationResult(
                passed=False,
                issues=[
                    f"Task '{task.name}' result missing required field(s): {missing}"
                ],
            )
        return VerificationResult(passed=True, issues=[], concerns=self._judge(task))

    def _judge(self, task: Task) -> List[str]:
        """Optional LLM-judge (Section 3.9): only runs if a gateway was
        supplied and is reachable; never raises, never affects `passed`."""
        if self.llm_gateway is None or self._judge_unavailable:
            return []
        try:
            response = self.llm_gateway.generate(
                role="critic",
                system=CRITIC_JUDGE_SYSTEM_PROMPT,
                user=(
                    f"Task: {task.name}\nContract: {task.output_contract.description}\n"
                    f"Output: {task.result}"
                ),
            )
        except LLMUnavailableError:
            self._judge_unavailable = True
            return []
        verdict = response.text.strip()
        if not verdict or verdict.lower() == "none":
            return []
        return [verdict]

    def verify_graph(self, graph: TaskGraph) -> VerificationResult:
        all_issues: List[str] = []
        all_concerns: List[str] = []
        for task in graph.tasks.values():
            result = self.verify_task(task)
            all_issues.extend(result.issues)
            all_concerns.extend(f"{task.name}: {c}" for c in result.concerns)
        return VerificationResult(
            passed=len(all_issues) == 0, issues=all_issues, concerns=all_concerns
        )

    def suggest_replan(self, graph: TaskGraph, verification: VerificationResult) -> Optional[str]:
        """Turns `verification.issues` into a targeted re-planning hint
        fed back into PlannerAgent.decompose()."""
        if verification.passed or not verification.issues:
            return None

        issues_summary = "; ".join(verification.issues)
        failed_tasks = [t.name for t in graph.tasks.values() if t.status != TaskStatus.SUCCEEDED]
        task_info = f" Failed task(s): {', '.join(failed_tasks)}." if failed_tasks else ""

        return (
            f"Original goal was: {graph.goal}. "
            f"Previous execution had issues:{task_info} {issues_summary}. "
            f"Please produce a refined, corrected plan addressing these issues."
        )

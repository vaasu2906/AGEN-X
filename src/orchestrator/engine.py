"""
WorkflowEngine — runs the Planner -> Executor -> Critic loop and
checkpoints the resulting RunState after each run.
"""
from __future__ import annotations

import inspect
import uuid
from typing import Any, Dict, List, Optional

from src.agents.critic import CriticAgent
from src.agents.executor import ExecutorAgent
from src.agents.planner import PlannerAgent
from src.llm.gateway import ModelGateway
from src.orchestrator.graph import TaskStatus
from src.orchestrator.state import RunState, RunStateStore, VerificationResult
from src.tools.bootstrap import build_default_registry
from src.tools.connectors.mail_connector import validate_email_address


class WorkflowEngine:
    def __init__(
        self,
        planner: Optional[PlannerAgent] = None,
        executor: Optional[ExecutorAgent] = None,
        critic: Optional[CriticAgent] = None,
        state_store: Optional[RunStateStore] = None,
        max_replans: int = 2,
    ):
        self.planner = planner or PlannerAgent()
        self.executor = executor or ExecutorAgent(tools=build_default_registry().as_tool_map())
        self.critic = critic or CriticAgent(llm_gateway=ModelGateway(role="critic"))
        self.state_store = state_store or RunStateStore()
        self.max_replans = max_replans

    def _plan(self, goal: str, context: Optional[Dict[str, Any]] = None):
        sig = inspect.signature(self.planner.run)
        if "context" in sig.parameters:
            return self.planner.run(goal, context=context)
        return self.planner.run(goal)

    def _run_executor(self, graph, pause_on_email: bool = False) -> None:
        if pause_on_email and "pause_on_tools" in inspect.signature(self.executor.run).parameters:
            self.executor.run(graph, pause_on_tools={"email"})
        else:
            self.executor.run(graph)

    def run(
        self,
        goal: str,
        run_id: Optional[str] = None,
        context: Optional[Dict[str, Any]] = None,
        pause_on_email: bool = False,
    ) -> RunState:
        run_id = run_id or uuid.uuid4().hex[:12]
        log = [f"Decomposing goal: {goal!r}"]

        graph = self._plan(goal, context=context)
        log.append(f"Planner produced {len(graph.tasks)} task(s).")

        initial_attachments = (context or {}).get("attachments")
        if isinstance(initial_attachments, list) and initial_attachments:
            for t in graph.topological_order():
                if t.tool_name == "email":
                    existing = list((t.tool_args or {}).get("attachments") or [])
                    t.tool_args = {**(t.tool_args or {}), "attachments": existing + initial_attachments}

        attempts = 0
        verification: VerificationResult
        while True:
            self._run_executor(graph, pause_on_email=pause_on_email)

            if pause_on_email:
                paused_task = next(
                    (
                        t
                        for t in graph.topological_order()
                        if t.tool_name == "email" and t.status == TaskStatus.READY
                    ),
                    None,
                )
                if paused_task is not None:
                    args = dict(paused_task.tool_args or {})
                    pending_approval = {
                        "task_id": paused_task.id,
                        "task_name": paused_task.name,
                        "tool_name": "email",
                        "to": str(args.get("to") or ""),
                        "subject": str(args.get("subject") or ""),
                        "body": str(args.get("body") or ""),
                        "attachments": list(args.get("attachments") or []),
                    }
                    log.append(
                        f"Approval required: waiting for user confirmation before sending email to {pending_approval['to'] or 'recipient'}."
                    )
                    state = RunState(
                        run_id=run_id,
                        goal=goal,
                        graph=graph,
                        replan_attempts=attempts,
                        log=log,
                        verification=VerificationResult(
                            passed=False,
                            issues=["Awaiting user approval before sending email."],
                        ),
                        awaiting_approval=True,
                        pending_approval=pending_approval,
                    )
                    self.state_store.save(state)
                    return state

            verification = self.critic.run(graph)
            outcome = "passed" if verification.passed else "found issues"
            log.append(f"Critic {outcome} on attempt {attempts + 1}.")
            for concern in getattr(verification, "concerns", []):
                log.append(f"Critic-judge concern (non-binding): {concern}")

            if verification.passed or attempts >= self.max_replans:
                break

            replan_hint = self.critic.suggest_replan(graph, verification)
            if replan_hint is None:
                log.append("Critic found issues but no re-plan hint was available; stopping.")
                break
            attempts += 1
            log.append(f"Re-planning (attempt {attempts}): {replan_hint}")
            graph = self._plan(replan_hint, context=context)

        state = RunState(
            run_id=run_id,
            goal=goal,
            graph=graph,
            replan_attempts=attempts,
            log=log,
            verification=verification,
        )
        self.state_store.save(state)
        return state

    def approve_email_and_resume(
        self,
        run_id: str,
        approved: bool,
        to: Optional[str] = None,
        subject: Optional[str] = None,
        body: Optional[str] = None,
        attachments: Optional[List[Dict[str, Any]]] = None,
    ) -> RunState:
        state = self.state_store.load(run_id)
        if state is None:
            raise KeyError(f"No run with id '{run_id}'.")
        if not state.awaiting_approval or not state.pending_approval:
            raise ValueError("This workflow run is not awaiting email approval.")

        target_id = state.pending_approval.get("task_id")
        target_name = state.pending_approval.get("task_name")
        email_task = state.graph.tasks.get(target_id) if target_id else None
        if email_task is None and target_name:
            email_task = next(
                (t for t in state.graph.topological_order() if t.name == target_name),
                None,
            )
        if email_task is None:
            email_task = next(
                (
                    t
                    for t in state.graph.topological_order()
                    if t.tool_name == "email" and t.status == TaskStatus.READY
                ),
                None,
            )
        if email_task is None:
            raise ValueError("Pending email task could not be found in workflow graph.")

        if not approved:
            email_task.status = TaskStatus.FAILED
            email_task.error = "Email delivery cancelled by user before sending."
            for t in state.graph.topological_order():
                if t.status in (TaskStatus.PENDING, TaskStatus.READY):
                    deps = [state.graph.get(d) for d in t.depends_on]
                    if any(d and d.status in (TaskStatus.FAILED, TaskStatus.SKIPPED) for d in deps):
                        t.status = TaskStatus.SKIPPED
            state.awaiting_approval = False
            state.pending_approval = None
            state.log.append("User rejected the email draft. No email was sent.")
            state.verification = VerificationResult(
                passed=False, issues=["Email sending rejected by user."]
            )
            self.state_store.save(state)
            return state

        args = dict(email_task.tool_args or {})
        if to is not None:
            args["to"] = validate_email_address(to) if to.strip() else ""
        elif str(args.get("to") or "").strip():
            args["to"] = validate_email_address(str(args["to"]))
        if not str(args.get("to") or "").strip():
            raise ValueError("A valid recipient email address ('to') is required before sending.")
        if subject is not None:
            args["subject"] = subject.strip() or str(args.get("subject") or "Notification")
        if body is not None:
            args["body"] = body
        if not str(args.get("body") or "").strip():
            raise ValueError("Email body cannot be empty.")
        if attachments is not None:
            args["attachments"] = attachments

        email_task.tool_args = args
        state.awaiting_approval = False
        state.pending_approval = None
        state.log.append(
            f"User approved email draft to {args['to']}. Resuming workflow execution..."
        )

        self._run_executor(state.graph, pause_on_email=False)
        verification = self.critic.run(state.graph)
        outcome = "passed" if verification.passed else "found issues"
        state.log.append(f"Critic {outcome} after approval.")
        for concern in getattr(verification, "concerns", []):
            state.log.append(f"Critic-judge concern (non-binding): {concern}")
        state.verification = verification
        self.state_store.save(state)
        return state

    def resume(self, run_id: str) -> RunState:
        state = self.state_store.load(run_id)
        if state is None:
            raise KeyError(f"No saved run with id '{run_id}'")
        return state

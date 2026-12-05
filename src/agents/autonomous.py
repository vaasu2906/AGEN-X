"""
Autonomous Antigravity-style Agent Engine (`plan -> execute -> observe -> revise`).

Features:
- Multi-turn conversational sessions persisted in data/agent_sessions.json
- Iterative plan -> execute -> observe -> revise loop up to max_steps
- Full tool execution via ToolRegistry (filesystem, shell, web_search, github, email, database, crm, spreadsheet)
- Full project scaffolding & test-driven verification inside isolated workspace sandboxes
- Safety permission gating (ApprovalGate) for destructive/external actions
- Append-only hash-chained audit logging (AuditLogger) and token/cost tracking
- Real-time event log for SSE streaming to the chat UI
"""
from __future__ import annotations

import datetime
import json
import os
import re
import sys
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from src.agents.planner import compose_email_with_llm, parse_email_intent
from src.agents.project_scaffolder import generate_project_files
from src.governance.approval_gate import (
    ApprovalGate,
    ApprovalRequiredError,
    SandboxViolationError,
    approval_gate as default_approval_gate,
)
from src.llm.client import LLMClient, LLMUnavailableError
from src.llm.gateway import ModelGateway
from src.llm.providers import check_ollama_status, llm_settings_store, start_local_ollama
from src.memory.session_memory import SessionMemory, session_memory as default_session_memory
from src.observability.audit_logger import AuditLogger, audit_logger as default_audit_logger
from src.observability.tracer import start_span
from src.tools.bootstrap import build_default_registry
from src.tools.connectors.filesystem_connector import FilesystemConnector
from src.tools.connectors.mail_connector import validate_email_address
from src.tools.connectors.shell_connector import ShellConnector
from src.tools.registry import ToolRegistry

DATA_DIR = Path(__file__).resolve().parents[2] / "data"
DEFAULT_SESSIONS_PATH = DATA_DIR / "agent_sessions.json"
DEFAULT_SANDBOX_ROOT = DATA_DIR / "sandboxes"


def _iso_now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


AUTONOMOUS_SYSTEM_PROMPT = """You are AGEN-X, an autonomous software engineering and workflow automation agent modeled on Antigravity.

You operate in an iterative loop: PLAN -> EXECUTE -> OBSERVE -> REVISE -> FINISH.
You work inside an isolated workspace sandbox and continue autonomously without asking the user step-by-step, ONLY stopping to ask the user on genuinely blocking ambiguities or destructive/external confirmations.

Available tools:
- "filesystem": {"operation": "read_file|write_file|edit_file|delete_file|list_dir|search_files", "path": "...", "content": "...", "search": "...", "replace": "...", "pattern": "..."}
- "shell": {"command": "...", "timeout_seconds": 60}
- "web_search": {"query": "...", "max_results": 5}
- "github": {"action": "get_issue|get_repo|read_file|fork_repo|create_pr", "owner": "...", "repo": "...", "issue_number": 1, ...}
- "email": {"to": "recipient@example.com", "subject": "...", "body": "..."} (IMPORTANT: Always compose a full-fledged, properly formatted ready-to-send email with a concise Subject, a courteous Salutation, 2-3 well-written paragraphs in "body", and a polite closing & sign-off — NEVER echo the user's raw instruction or command!)
- "database": {"operation": "query|execute", "sql": "..."}
- "crm": {"object_type": "contact|deal", "action": "list|get|create|update", ...}
- "spreadsheet": {"operation": "read|write|append", "sheet_name": "...", "rows": [...]}
- "rag": {"operation": "query|search|ingest_text|list_docs|stats", "query": "...", "text": "...", "modality": "all|text|code|document|table|image|audio", "top_k": 5}
- "mcp": {"operation": "list_servers|list_tools|discover|call_tool|read_resource", "server_id": "...", "tool_name": "...", "arguments": {...}, "uri": "..."}
- "railway": {"operation": "plan|list|get|pre_warm|execute|confirm_captcha|authorize_payment|stations", "command": "...", "booking_id": "..."}
(Note: discovered MCP tools can also be invoked as "mcp:<server_id>:<tool_name>" with the remote tool's arguments directly.)

On each turn, respond with ONLY ONE JSON object:
{
  "thought": "Brief reasoning about current state and next step",
  "tasks": [
    {"id": "t1", "title": "Short imperative step", "status": "done|in_progress|pending|failed"}
  ],
  "action": {
    "type": "tool|ask_human|finish",
    "tool": "tool_name_if_tool",
    "args": {},
    "question": "question_if_ask_human",
    "summary": "final_markdown_summary_if_finish"
  }
}
"""


@dataclass
class AgentSession:
    session_id: str
    title: str = "New Agent Session"
    workspace_dir: str = ""
    status: str = "idle"  # idle | running | awaiting_approval | completed | failed
    created_at: str = field(default_factory=_iso_now)
    updated_at: str = field(default_factory=_iso_now)
    messages: List[Dict[str, Any]] = field(default_factory=list)
    tasks: List[Dict[str, Any]] = field(default_factory=list)
    tool_calls: List[Dict[str, Any]] = field(default_factory=list)
    pending_approval: Optional[Dict[str, Any]] = None
    generated_project: Optional[Dict[str, Any]] = None
    events: List[Dict[str, Any]] = field(default_factory=list)
    user_email: Optional[str] = None
    user_name: Optional[str] = None
    staged_email_attachments: List[Dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "AgentSession":
        known = {f.name for f in cls.__dataclass_fields__.values()}  # type: ignore[attr-defined]
        return cls(**{k: v for k, v in data.items() if k in known})


class AutonomousAgentEngine:
    """Autonomous multi-turn agent engine with sandboxed execution & SSE events."""

    def __init__(
        self,
        store_path: Path | str = DEFAULT_SESSIONS_PATH,
        sandbox_root: Path | str = DEFAULT_SANDBOX_ROOT,
        registry: Optional[ToolRegistry] = None,
        gateway: Optional[ModelGateway] = None,
        gate: Optional[ApprovalGate] = None,
        auditor: Optional[AuditLogger] = None,
        memory: Optional[SessionMemory] = None,
        max_steps: int = 12,
    ):
        self.store_path = Path(store_path)
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        self.sandbox_root = Path(sandbox_root).resolve()
        self.sandbox_root.mkdir(parents=True, exist_ok=True)

        self.registry = registry or self._build_sandboxed_registry()
        self.gateway = gateway or ModelGateway(role="planner")
        self.gate = gate or default_approval_gate
        self.auditor = auditor or default_audit_logger
        self.memory = memory or default_session_memory
        self.max_steps = max_steps

        self._lock = threading.Lock()
        self._sessions: Dict[str, AgentSession] = {}
        self._load()

    def _build_sandboxed_registry(self) -> ToolRegistry:
        reg = build_default_registry()
        # Re-bind filesystem and shell to this engine's sandbox_root
        reg._tools["filesystem"] = FilesystemConnector(sandbox_root=self.sandbox_root)
        reg._tools["shell"] = ShellConnector(sandbox_root=self.sandbox_root)
        return reg

    def _load(self) -> None:
        if not self.store_path.exists():
            return
        recovered = False
        try:
            raw = json.loads(self.store_path.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                for item in raw:
                    sess = AgentSession.from_dict(item)
                    if sess.status == "running":
                        sess.status = "failed"
                        msg = "Previous turn was interrupted by a server restart. Please resend your message."
                        sess.messages.append(
                            {
                                "id": f"msg_{uuid.uuid4().hex[:8]}",
                                "role": "assistant",
                                "content": msg,
                                "timestamp": _iso_now(),
                                "error": True,
                            }
                        )
                        sess.events.append(
                            {
                                "id": len(sess.events) + 1,
                                "timestamp": _iso_now(),
                                "type": "error",
                                "data": {"message": msg},
                            }
                        )
                        sess.updated_at = _iso_now()
                        recovered = True
                    self._sessions[sess.session_id] = sess
        except Exception:
            self._sessions = {}
            return
        if recovered:
            self._save()

    def _save(self) -> None:
        with self._lock:
            payload = [s.to_dict() for s in self._sessions.values()]
            tmp = self.store_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            tmp.replace(self.store_path)

    def create_session(
        self,
        title: str = "New Agent Session",
        user_email: Optional[str] = None,
        user_name: Optional[str] = None,
    ) -> AgentSession:
        sid = f"sess_{uuid.uuid4().hex[:8]}"
        ws = (self.sandbox_root / sid).resolve()
        ws.mkdir(parents=True, exist_ok=True)
        sess = AgentSession(
            session_id=sid,
            title=title,
            workspace_dir=str(ws),
            user_email=user_email,
            user_name=user_name,
        )
        self._sessions[sid] = sess
        self._save()
        return sess

    def list_sessions(self) -> List[Dict[str, Any]]:
        sessions = list(self._sessions.values())
        sessions.sort(key=lambda s: s.updated_at, reverse=True)
        return [s.to_dict() for s in sessions]

    def get_session(self, session_id: str) -> Optional[AgentSession]:
        return self._sessions.get(session_id)

    def _emit(self, sess: AgentSession, event_type: str, data: Dict[str, Any]) -> None:
        sess.events.append(
            {
                "id": len(sess.events) + 1,
                "timestamp": _iso_now(),
                "type": event_type,
                "data": data,
            }
        )
        if len(sess.events) > 300:
            sess.events = sess.events[-300:]
        sess.updated_at = _iso_now()
        self._save()

    def run_message(
        self,
        session_id: Optional[str],
        message: str,
        user_email: Optional[str] = None,
        user_name: Optional[str] = None,
        attachments: Optional[List[Dict[str, Any]]] = None,
        auto_approve_categories: Optional[Set[str]] = None,
        background: bool = False,
    ) -> AgentSession:
        if not message or not message.strip():
            raise ValueError("Message must not be empty.")
        clean_msg = message.strip()

        sess = self.get_session(session_id) if session_id else None
        if sess is None:
            title = clean_msg[:56] + ("..." if len(clean_msg) > 56 else "")
            sess = self.create_session(title=title, user_email=user_email, user_name=user_name)
        else:
            if user_email:
                sess.user_email = user_email
            if user_name:
                sess.user_name = user_name
        if sess.title == "New Agent Session":
            sess.title = clean_msg[:56] + ("..." if len(clean_msg) > 56 else "")

        sess.messages.append(
            {
                "id": f"msg_{uuid.uuid4().hex[:8]}",
                "role": "user",
                "content": clean_msg,
                "timestamp": _iso_now(),
            }
        )
        self.memory.append_message(sess.session_id, "user", clean_msg)
        sess.status = "running"
        sess.pending_approval = None
        if attachments is not None:
            sess.staged_email_attachments = list(attachments)
        self._emit(sess, "user_message", {"content": clean_msg})
        self.auditor.log(sess.session_id, {"type": "user_message", "content": clean_msg}, actor="user")

        if background:
            t = threading.Thread(
                target=self._run_loop_safe,
                args=(sess, clean_msg, auto_approve_categories),
                daemon=True,
            )
            t.start()
            return sess

        self._run_loop_safe(sess, clean_msg, auto_approve_categories)
        return sess

    def _run_loop_safe(
        self,
        sess: AgentSession,
        user_message: str,
        auto_approve_categories: Optional[Set[str]] = None,
    ) -> None:
        try:
            with start_span("autonomous_agent_turn", {"session_id": sess.session_id}):
                try:
                    # Prefer genuine LLM-driven plan->execute->observe->revise loop if available
                    self._run_llm_loop(sess, user_message, auto_approve_categories)
                except LLMUnavailableError:
                    self._run_deterministic_autonomous_loop(
                        sess, user_message, auto_approve_categories
                    )
        except ApprovalRequiredError as req_err:
            req = req_err.approval_request
            sess.status = "awaiting_approval"
            sess.pending_approval = req.to_dict()
            for t in sess.tasks:
                if t.get("status") == "in_progress":
                    t["status"] = "blocked"
            self._emit(sess, "approval_required", req.to_dict())
            self._save()
        except Exception as exc:
            sess.status = "failed"
            err_text = f"Agent encountered an error: {exc}"
            sess.messages.append(
                {
                    "id": f"msg_{uuid.uuid4().hex[:8]}",
                    "role": "assistant",
                    "content": err_text,
                    "timestamp": _iso_now(),
                    "error": True,
                }
            )
            self.auditor.log(sess.session_id, {"type": "error", "error": str(exc)}, actor="agent")
            self._emit(sess, "error", {"message": err_text})
        finally:
            self._save()

    def _execute_tool(
        self,
        sess: AgentSession,
        tool_name: str,
        args: Dict[str, Any],
        workspace_rel: Optional[str] = None,
        auto_approve_categories: Optional[Set[str]] = None,
    ) -> Dict[str, Any]:
        # Allow direct shorthand "mcp:<server_id>:<remote_tool>"
        if tool_name.startswith("mcp:") and tool_name.count(":") >= 2:
            _, server_id, remote_tool = tool_name.split(":", 2)
            tool_name = "mcp"
            args = {
                "operation": "call_tool",
                "server_id": server_id,
                "tool_name": remote_tool,
                "arguments": args or {},
            }

        call_args = dict(args or {})
        if tool_name in ("filesystem", "shell") and "workspace" not in call_args:
            call_args["workspace"] = workspace_rel or sess.session_id
        if tool_name == "email":
            if not str(call_args.get("to") or "").strip() and sess.user_email:
                call_args["to"] = sess.user_email
            if not call_args.get("attachments") and sess.staged_email_attachments:
                call_args["attachments"] = list(sess.staged_email_attachments)

        # Check governance permission gate BEFORE execution
        self.gate.check_or_request(
            run_id=sess.session_id,
            tool_name=tool_name,
            args=call_args,
            auto_approve_categories=auto_approve_categories,
        )

        call_id = f"tc_{uuid.uuid4().hex[:8]}"
        call_record: Dict[str, Any] = {
            "id": call_id,
            "tool": tool_name,
            "args": call_args,
            "status": "running",
            "timestamp": _iso_now(),
        }
        sess.tool_calls.append(call_record)
        self._emit(sess, "tool_call", call_record)
        self.auditor.log(
            sess.session_id,
            {"type": "tool_call", "tool": tool_name, "args": call_args},
            actor="agent",
        )

        t0 = time.perf_counter()
        try:
            tool = self.registry.get(tool_name)
            result = tool.run(call_args)
            if tool_name == "email":
                sess.staged_email_attachments = []
            call_record["status"] = "succeeded"
            call_record["result"] = result
            call_record["duration_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
            self._emit(sess, "tool_result", call_record)
            self.auditor.log(
                sess.session_id,
                {"type": "tool_result", "tool": tool_name, "status": "succeeded"},
                actor="agent",
            )
            return result
        except Exception as exc:
            call_record["status"] = "failed"
            call_record["error"] = str(exc)
            call_record["duration_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
            self._emit(sess, "tool_result", call_record)
            self.auditor.log(
                sess.session_id,
                {"type": "tool_result", "tool": tool_name, "status": "failed", "error": str(exc)},
                actor="agent",
            )
            raise

    def _run_llm_loop(
        self,
        sess: AgentSession,
        user_message: str,
        auto_approve_categories: Optional[Set[str]],
    ) -> None:
        """True multi-step LLM ReAct loop: plan -> execute -> observe -> revise."""
        history = self.memory.get_messages(sess.session_id, limit=20)
        loop_messages: List[Dict[str, str]] = [
            {"role": "system", "content": AUTONOMOUS_SYSTEM_PROMPT},
            *[
                {"role": m["role"], "content": m["content"]}
                for m in history
                if m.get("role") in ("user", "assistant")
            ],
        ]
        if sess.user_email:
            loop_messages.append(
                {
                    "role": "system",
                    "content": f"Session workspace: {sess.session_id}. Authenticated user email: {sess.user_email}.",
                }
            )
        # Provide live Multimodal RAG & MCP capability summary to planner LLM
        try:
            rag_tool = self.registry.get("rag")
            rag_stats = rag_tool.run({"operation": "stats"}).get("stats", {})
            mcp_tool = self.registry.get("mcp")
            mcp_tools = mcp_tool.run({"operation": "list_tools"}).get("tools", [])
            mcp_summary = ", ".join(t.get("qualified_name", "") for t in mcp_tools[:15]) or "none connected"
            loop_messages.append(
                {
                    "role": "system",
                    "content": (
                        f"Multimodal RAG index: {rag_stats.get('total_documents', 0)} document(s), "
                        f"modalities={rag_stats.get('modalities', {})}. "
                        f"Discovered MCP tools: {mcp_summary}."
                    ),
                }
            )
        except Exception:
            pass

        if "PYTEST_CURRENT_TEST" not in os.environ:
            try:
                if llm_settings_store.get().active_provider in ("hermes", "ollama", "auto"):
                    if not check_ollama_status().get("running"):
                        start_local_ollama(wait_seconds=6.0)
            except Exception:
                pass

        for step_idx in range(1, self.max_steps + 1):
            response = self.gateway.chat(messages=loop_messages, role="planner", max_tokens=800)
            try:
                step_json = LLMClient.extract_json(response.text)
            except (ValueError, json.JSONDecodeError):
                plain_reply = (response.text or "").strip()
                if not plain_reply:
                    raise
                if not sess.tasks:
                    sess.tasks = [{"id": "t1", "title": "Respond to user request", "status": "done"}]
                    self._emit(sess, "plan_updated", {"tasks": sess.tasks})
                sess.status = "completed"
                self._finalize_assistant_message(sess, plain_reply)
                return

            thought = step_json.get("thought") or ""
            if thought:
                self._emit(sess, "thought", {"step": step_idx, "text": thought})
                self.auditor.log(
                    sess.session_id, {"type": "thought", "step": step_idx, "text": thought}, actor="agent"
                )

            if isinstance(step_json.get("tasks"), list):
                sess.tasks = step_json["tasks"]
                self._emit(sess, "plan_updated", {"tasks": sess.tasks})
                self.auditor.log(
                    sess.session_id, {"type": "plan", "tasks": sess.tasks}, actor="agent"
                )

            action = step_json.get("action") or {}
            act_type = str(action.get("type") or "finish").lower()

            if act_type == "tool":
                tool_name = str(action.get("tool") or "")
                args = action.get("args") or {}
                try:
                    obs = self._execute_tool(
                        sess,
                        tool_name,
                        args,
                        workspace_rel=sess.session_id,
                        auto_approve_categories=auto_approve_categories,
                    )
                    obs_text = json.dumps(obs, default=str)[:4000]
                except ApprovalRequiredError:
                    raise
                except Exception as exc:
                    obs_text = json.dumps({"error": str(exc)})

                loop_messages.append({"role": "assistant", "content": response.text})
                loop_messages.append(
                    {
                        "role": "user",
                        "content": f"OBSERVATION from '{tool_name}':\n{obs_text}\nContinue to the next step or finish.",
                    }
                )
                continue

            if act_type == "ask_human":
                question = str(action.get("question") or "Please confirm how to proceed.")
                sess.status = "awaiting_approval"
                self._finalize_assistant_message(sess, question)
                return

            summary = str(
                action.get("summary")
                or step_json.get("summary")
                or step_json.get("response")
                or step_json.get("answer")
                or thought
                or response.text.strip()
                or "Task completed."
            )
            sess.status = "completed"
            self._finalize_assistant_message(sess, summary)
            return

        sess.status = "completed"
        self._finalize_assistant_message(
            sess, "Completed maximum autonomous iterations. Review the task list and tool outputs for details."
        )

    def _run_deterministic_autonomous_loop(
        self,
        sess: AgentSession,
        user_message: str,
        auto_approve_categories: Optional[Set[str]],
    ) -> None:
        """Zero-setup autonomous plan -> execute -> observe -> revise fallback."""
        g = user_message.lower()

        # 1. Detect project scaffolding intent
        is_project_build = any(
            k in g for k in ("build ", "create ", "scaffold ", "generate ", "make a ", "make an ")
        ) and any(
            k in g
            for k in (
                "app",
                "api",
                "project",
                "cli",
                "service",
                "tracker",
                "website",
                "platform",
                "todo",
                "notes",
                "blog",
            )
        )
        if is_project_build:
            self._autonomous_scaffold_and_verify(sess, user_message, auto_approve_categories)
            return

        # 2. Detect follow-up test / feature edit inside an existing project workspace
        if sess.generated_project and any(
            k in g for k in ("test", "add ", "edit ", "update ", "fix ", "list files", "show files")
        ):
            self._autonomous_followup_project_edit(sess, user_message, auto_approve_categories)
            return

        # 3. Detect email sending intent
        has_email_addr = bool(re.search(r"[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-]+", user_message))
        if has_email_addr or any(
            k in g for k in ("send email", "send an email", "send a mail", "email me", "email to", "mail ", "send message", "good morning message")
        ):
            self._autonomous_send_email(sess, user_message, auto_approve_categories)
            return

        # 4. Detect DOTS Railway Tatkal Booking intent
        if any(
            k in g
            for k in (
                "tatkal",
                "irctc",
                "book my ticket",
                "train ticket",
                "railway booking",
                "dots railway",
            )
        ):
            self._autonomous_railway_plan(sess, user_message, auto_approve_categories)
            return

        # 5. Detect Multimodal RAG & MCP intents BEFORE generic web search
        if any(
            k in g
            for k in (
                "knowledge base",
                "rag ",
                " rag",
                "search docs",
                "search documents",
                "from uploaded",
                "indexed docs",
                "multimodal rag",
            )
        ):
            self._autonomous_rag_query(sess, user_message, auto_approve_categories)
            return

        if "mcp" in g or "model context protocol" in g:
            self._autonomous_mcp_inspect(sess, user_message, auto_approve_categories)
            return

        # 5. Detect web search / research intent
        if any(k in g for k in ("search", "research", "look up", "find online", "what is ", "latest ")):
            self._autonomous_web_research(sess, user_message, auto_approve_categories)
            return

        # 6. Detect database / CRM intent
        if any(k in g for k in ("invoice", "database", "sql", "overdue")):
            self._autonomous_db_query(sess, user_message, auto_approve_categories)
            return

        if any(k in g for k in ("crm", "contact", "deal", "customer")):
            self._autonomous_crm_lookup(sess, user_message, auto_approve_categories)
            return

        # 7. Generic workspace inspection
        sess.tasks = [
            {"id": "t1", "title": "Understand goal & inspect workspace", "status": "in_progress"},
            {"id": "t2", "title": "Respond with next actions", "status": "pending"},
        ]
        self._emit(sess, "plan_updated", {"tasks": sess.tasks})
        listing = self._execute_tool(
            sess, "filesystem", {"operation": "list_dir", "path": "."}, workspace_rel=sess.session_id
        )
        sess.tasks[0]["status"] = "done"
        sess.tasks[1]["status"] = "done"
        self._emit(sess, "plan_updated", {"tasks": sess.tasks})
        sess.status = "completed"
        entries_count = len(listing.get("entries") or [])
        self._finalize_assistant_message(
            sess,
            f"Workspace `{sess.session_id}` inspected ({entries_count} entries). "
            "You can ask me to build an entire project (e.g., *\"build a todo app with auth and tests\"*), "
            "search the web, send an email, query the database/CRM, or resolve a GitHub issue.",
        )

    def _autonomous_scaffold_and_verify(
        self,
        sess: AgentSession,
        user_message: str,
        auto_approve_categories: Optional[Set[str]],
    ) -> None:
        spec, files = generate_project_files(user_message)
        project_rel = f"{sess.session_id}/{spec.project_slug}"

        sess.tasks = [
            {"id": "t1", "title": f"Design architecture for {spec.title}", "status": "in_progress"},
            {"id": "t2", "title": f"Scaffold {len(files)} source, config & doc files", "status": "pending"},
            {"id": "t3", "title": "Run automated test suite in sandbox", "status": "pending"},
            {"id": "t4", "title": "Observe test output & verify runnable project", "status": "pending"},
        ]
        self._emit(sess, "plan_updated", {"tasks": sess.tasks})
        self._emit(
            sess,
            "thought",
            {
                "step": 1,
                "text": f"Designing {spec.title} ({'CLI' if spec.is_cli else 'FastAPI + SQLite + Auth'}) in sandbox '{project_rel}'.",
            },
        )
        self.auditor.log(sess.session_id, {"type": "plan", "tasks": sess.tasks}, actor="agent")

        sess.tasks[0]["status"] = "done"
        sess.tasks[1]["status"] = "in_progress"
        self._emit(sess, "plan_updated", {"tasks": sess.tasks})

        created_files: List[str] = []
        for rel_path, content in files.items():
            self._execute_tool(
                sess,
                "filesystem",
                {"operation": "write_file", "path": rel_path, "content": content},
                workspace_rel=project_rel,
                auto_approve_categories=auto_approve_categories,
            )
            created_files.append(rel_path)

        sess.tasks[1]["status"] = "done"
        sess.tasks[2]["status"] = "in_progress"
        self._emit(sess, "plan_updated", {"tasks": sess.tasks})

        # Step 3: Execute pytest inside the generated project sandbox
        test_res = self._execute_tool(
            sess,
            "shell",
            {"command": f'"{sys.executable}" -m pytest -v', "timeout_seconds": 60},
            workspace_rel=project_rel,
            auto_approve_categories=auto_approve_categories,
        )

        # Observe & Revise if any issue occurred
        if test_res.get("exit_code") != 0:
            self._emit(
                sess,
                "thought",
                {"step": 3, "text": f"Observed non-zero test exit code; revising project configuration and re-running."},
            )
            # Ensure PYTHONPATH=. for pytest if needed and retry
            test_res = self._execute_tool(
                sess,
                "shell",
                {"command": f'"{sys.executable}" -m pytest -v --rootdir=.', "timeout_seconds": 60},
                workspace_rel=project_rel,
                auto_approve_categories=auto_approve_categories,
            )

        passed = test_res.get("exit_code") == 0
        sess.tasks[2]["status"] = "done" if passed else "failed"
        sess.tasks[3]["status"] = "done" if passed else "failed"
        self._emit(sess, "plan_updated", {"tasks": sess.tasks})

        project_abs = str((self.sandbox_root / project_rel).resolve())
        run_cmd = "python -m app.cli --help" if spec.is_cli else "uvicorn app.main:app --reload"
        sess.generated_project = {
            "name": spec.title,
            "slug": spec.project_slug,
            "workspace_rel": project_rel,
            "path": project_abs,
            "files": created_files,
            "tests_passed": passed,
            "test_output": (test_res.get("stdout") or "") + (test_res.get("stderr") or ""),
            "run_command": run_cmd,
        }
        sess.status = "completed" if passed else "failed"

        summary = (
            f"### {spec.title} Scaffolded & Verified\n\n"
            f"- **Location**: `{project_abs}`\n"
            f"- **Files Created ({len(created_files)})**: {', '.join(f'`{f}`' for f in created_files)}\n"
            f"- **Test Verification**: `pytest` **{'PASSED' if passed else 'FAILED'}** (exit code `{test_res.get('exit_code')}`)\n\n"
            f"```text\n{(test_res.get('stdout') or '').strip()[-1200:]}\n```\n\n"
            f"#### Run Locally\n```bash\ncd \"{project_abs}\"\n{run_cmd}\n```"
        )
        self._finalize_assistant_message(sess, summary)

    def _autonomous_followup_project_edit(
        self,
        sess: AgentSession,
        user_message: str,
        auto_approve_categories: Optional[Set[str]],
    ) -> None:
        proj = sess.generated_project or {}
        project_rel = proj.get("workspace_rel") or sess.session_id
        sess.tasks = [
            {"id": "t1", "title": "Inspect generated project files", "status": "in_progress"},
            {"id": "t2", "title": "Run project verification suite", "status": "pending"},
        ]
        self._emit(sess, "plan_updated", {"tasks": sess.tasks})

        listing = self._execute_tool(
            sess, "filesystem", {"operation": "list_dir", "path": "."}, workspace_rel=project_rel
        )
        sess.tasks[0]["status"] = "done"
        sess.tasks[1]["status"] = "in_progress"
        self._emit(sess, "plan_updated", {"tasks": sess.tasks})

        test_res = self._execute_tool(
            sess,
            "shell",
            {"command": f'"{sys.executable}" -m pytest -v', "timeout_seconds": 60},
            workspace_rel=project_rel,
            auto_approve_categories=auto_approve_categories,
        )
        passed = test_res.get("exit_code") == 0
        sess.tasks[1]["status"] = "done" if passed else "failed"
        self._emit(sess, "plan_updated", {"tasks": sess.tasks})
        sess.status = "completed" if passed else "failed"
        self._finalize_assistant_message(
            sess,
            f"Inspected `{project_rel}` ({len(listing.get('entries') or [])} files) and ran `pytest` "
            f"(exit code `{test_res.get('exit_code')}`):\n\n```text\n{(test_res.get('stdout') or '').strip()[-1000:]}\n```",
        )

    def _autonomous_send_email(
        self,
        sess: AgentSession,
        user_message: str,
        auto_approve_categories: Optional[Set[str]],
    ) -> None:
        to_addr, subject, body = compose_email_with_llm(
            user_message,
            default_recipient=sess.user_email,
            gateway=self.gateway,
            sender_name=sess.user_name,
        )
        sess.tasks = [
            {"id": "t1", "title": "Compose recipient, subject & natural email body", "status": "done"},
            {"id": "t2", "title": f"Send email to {to_addr or 'recipient'}", "status": "in_progress"},
        ]
        self._emit(sess, "plan_updated", {"tasks": sess.tasks})
        res = self._execute_tool(
            sess,
            "email",
            {"to": to_addr, "subject": subject, "body": body},
            auto_approve_categories=auto_approve_categories,
        )
        sess.tasks[1]["status"] = "done"
        self._emit(sess, "plan_updated", {"tasks": sess.tasks})
        sess.status = "completed"
        self._finalize_assistant_message(
            sess,
            f"Email status: **{res.get('status')}** via `{res.get('provider')}` to `{to_addr}`.\n\n"
            f"**Subject:** {subject}\n\n"
            f"```text\n{body}\n```\n\n{res.get('confirmation')}",
        )

    def _autonomous_web_research(
        self,
        sess: AgentSession,
        user_message: str,
        auto_approve_categories: Optional[Set[str]],
    ) -> None:
        sess.tasks = [
            {"id": "t1", "title": "Search the web for sources", "status": "in_progress"},
            {"id": "t2", "title": "Synthesize cited summary", "status": "pending"},
        ]
        self._emit(sess, "plan_updated", {"tasks": sess.tasks})
        res = self._execute_tool(
            sess,
            "web_search",
            {"query": user_message, "max_results": 5},
            auto_approve_categories=auto_approve_categories,
        )
        sess.tasks[0]["status"] = "done"
        sess.tasks[1]["status"] = "done"
        self._emit(sess, "plan_updated", {"tasks": sess.tasks})
        sess.status = "completed"
        items = res.get("results") or []
        if not items:
            summary = f"{res.get('confirmation', 'No external results returned.')}"
        else:
            lines = [f"- [{r['title']}]({r['url']}): {r['snippet']}" for r in items]
            summary = "### Web Search Results\n\n" + "\n".join(lines)
        self._finalize_assistant_message(sess, summary)

    def _autonomous_db_query(
        self,
        sess: AgentSession,
        user_message: str,
        auto_approve_categories: Optional[Set[str]],
    ) -> None:
        sess.tasks = [{"id": "t1", "title": "Query SQLite invoices database", "status": "in_progress"}]
        self._emit(sess, "plan_updated", {"tasks": sess.tasks})
        res = self._execute_tool(
            sess,
            "database",
            {"operation": "query", "sql": "SELECT * FROM invoices ORDER BY id"},
            auto_approve_categories=auto_approve_categories,
        )
        sess.tasks[0]["status"] = "done"
        self._emit(sess, "plan_updated", {"tasks": sess.tasks})
        sess.status = "completed"
        records = res.get("records") or []
        self._finalize_assistant_message(
            sess,
            f"Queried `invoices` table and observed **{len(records)}** row(s):\n```json\n{json.dumps(records, indent=2)}\n```",
        )

    def _autonomous_crm_lookup(
        self,
        sess: AgentSession,
        user_message: str,
        auto_approve_categories: Optional[Set[str]],
    ) -> None:
        sess.tasks = [{"id": "t1", "title": "Retrieve CRM records", "status": "in_progress"}]
        self._emit(sess, "plan_updated", {"tasks": sess.tasks})
        res = self._execute_tool(
            sess,
            "crm",
            {"object_type": "contact", "action": "list"},
            auto_approve_categories=auto_approve_categories,
        )
        sess.tasks[0]["status"] = "done"
        self._emit(sess, "plan_updated", {"tasks": sess.tasks})
        sess.status = "completed"
        records = res.get("records") or []
        self._finalize_assistant_message(
            sess,
            f"Retrieved **{len(records)}** CRM contact record(s):\n```json\n{json.dumps(records, indent=2)}\n```",
        )

    def _autonomous_rag_query(
        self,
        sess: AgentSession,
        user_message: str,
        auto_approve_categories: Optional[Set[str]],
    ) -> None:
        g = user_message.lower()
        if any(k in g for k in ("list docs", "list documents", "what is indexed", "show knowledge base")):
            sess.tasks = [{"id": "t1", "title": "List Multimodal RAG knowledge base documents", "status": "in_progress"}]
            self._emit(sess, "plan_updated", {"tasks": sess.tasks})
            res = self._execute_tool(
                sess,
                "rag",
                {"operation": "list_docs"},
                auto_approve_categories=auto_approve_categories,
            )
            sess.tasks[0]["status"] = "done"
            self._emit(sess, "plan_updated", {"tasks": sess.tasks})
            sess.status = "completed"
            docs = res.get("documents") or []
            self._finalize_assistant_message(
                sess,
                f"Multimodal RAG currently indexes **{len(docs)}** document(s):\n```json\n{json.dumps(docs[:20], indent=2, default=str)}\n```",
            )
            return

        sess.tasks = [
            {"id": "t1", "title": "Search Multimodal RAG vector & hybrid index", "status": "in_progress"},
            {"id": "t2", "title": "Synthesize grounded response with citations", "status": "pending"},
        ]
        self._emit(sess, "plan_updated", {"tasks": sess.tasks})
        res = self._execute_tool(
            sess,
            "rag",
            {"operation": "query", "query": user_message, "top_k": 5},
            auto_approve_categories=auto_approve_categories,
        )
        sess.tasks[0]["status"] = "done"
        sess.tasks[1]["status"] = "done"
        self._emit(sess, "plan_updated", {"tasks": sess.tasks})
        sess.status = "completed"
        answer = res.get("answer") or res.get("confirmation") or "No matching knowledge base content found."
        self._finalize_assistant_message(sess, str(answer))

    def _autonomous_mcp_inspect(
        self,
        sess: AgentSession,
        user_message: str,
        auto_approve_categories: Optional[Set[str]],
    ) -> None:
        sess.tasks = [
            {"id": "t1", "title": "Inspect configured MCP servers", "status": "in_progress"},
            {"id": "t2", "title": "List discovered MCP tools", "status": "pending"},
        ]
        self._emit(sess, "plan_updated", {"tasks": sess.tasks})
        srv_res = self._execute_tool(
            sess, "mcp", {"operation": "list_servers"}, auto_approve_categories=auto_approve_categories
        )
        sess.tasks[0]["status"] = "done"
        sess.tasks[1]["status"] = "in_progress"
        self._emit(sess, "plan_updated", {"tasks": sess.tasks})
        tools_res = self._execute_tool(
            sess, "mcp", {"operation": "list_tools"}, auto_approve_categories=auto_approve_categories
        )
        sess.tasks[1]["status"] = "done"
        self._emit(sess, "plan_updated", {"tasks": sess.tasks})
        sess.status = "completed"
        servers = srv_res.get("servers") or []
        tools = tools_res.get("tools") or []
        self._finalize_assistant_message(
            sess,
            f"### MCP Status\n\n"
            f"- **Configured MCP Servers**: {len(servers)}\n"
            f"- **Discovered MCP Tools**: {len(tools)}\n\n"
            f"Manage servers & run live probes from the **MCP Hub (`/mcp`)** page, or call tools directly via the `mcp` tool connector.",
        )

    def _autonomous_railway_plan(
        self,
        sess: AgentSession,
        user_message: str,
        auto_approve_categories: Optional[Set[str]],
    ) -> None:
        sess.tasks = [
            {"id": "t1", "title": "Parse route, date, class & passenger vault", "status": "in_progress"},
            {"id": "t2", "title": "Validate completeness & lock Tatkal window", "status": "pending"},
        ]
        self._emit(sess, "plan_updated", {"tasks": sess.tasks})
        res = self._execute_tool(
            sess,
            "railway",
            {"operation": "plan", "command": user_message, "user_email": sess.user_email},
            auto_approve_categories=auto_approve_categories,
        )
        booking = res.get("booking") or {}
        missing = booking.get("missing_fields") or []
        sess.tasks[0]["status"] = "done"
        sess.tasks[1]["status"] = "blocked" if missing else "done"
        self._emit(sess, "plan_updated", {"tasks": sess.tasks})
        sess.status = "completed"

        summary = res.get("summary") or ""
        if missing:
            reply = (
                f"### DOTS Railway Booking — Missing Mandatory Details\n\n"
                f"{summary}\n\n"
                f"Please provide the missing field(s) before locking the Tatkal schedule: "
                f"**{', '.join(missing)}** (or configure Passenger Vault & run interactively in **/railway**)."
            )
        else:
            reply = (
                f"### DOTS Railway Tatkal Booking Scheduled (`{booking.get('booking_id')}`)\n\n"
                f"{summary}\n\n"
                f"Manage T-15m pre-warm, execution, human CAPTCHA handoff, and UPI payment approval on **/railway**."
            )
        self._finalize_assistant_message(sess, reply)

    def approve_pending_action(
        self,
        session_id: str,
        approved: bool,
        updated_args: Optional[Dict[str, Any]] = None,
    ) -> AgentSession:
        sess = self.get_session(session_id)
        if not sess:
            raise KeyError(f"Session '{session_id}' not found.")
        pending = sess.pending_approval
        if not pending:
            raise ValueError("This session has no pending approval request.")

        exec_args = dict(pending.get("args") or {})
        if approved and isinstance(updated_args, dict):
            for k, v in updated_args.items():
                if v is not None:
                    exec_args[k] = v

        if approved and pending.get("tool_name") == "email":
            to_val = str(exec_args.get("to") or "").strip()
            if not to_val:
                raise ValueError("A valid recipient email address ('to') is required before sending.")
            exec_args["to"] = validate_email_address(to_val)
            exec_args["subject"] = str(exec_args.get("subject") or "").strip() or "Notification"
            body_val = str(exec_args.get("body") or "")
            if not body_val.strip():
                raise ValueError("Email body cannot be empty.")
            exec_args["body"] = body_val

        approval_id = pending["id"]
        self.gate.resolve(approval_id, approved=approved)
        sess.pending_approval = None

        if not approved:
            if pending.get("tool_name") == "email":
                sess.staged_email_attachments = []
            for t in sess.tasks:
                if t.get("status") in ("blocked", "in_progress"):
                    t["status"] = "failed"
            sess.status = "completed"
            self._emit(sess, "plan_updated", {"tasks": sess.tasks})
            self._finalize_assistant_message(
                sess, f"Action `{pending['category']}` rejected by user. No external changes were made."
            )
            return sess

        # Re-execute the approved tool call (using any user-reviewed edits) and finish
        sess.status = "running"
        try:
            res = self._execute_tool(
                sess,
                pending["tool_name"],
                exec_args,
                workspace_rel=sess.session_id,
            )
            for t in sess.tasks:
                if t.get("status") in ("blocked", "in_progress"):
                    t["status"] = "done"
            sess.status = "completed"
            self._emit(sess, "plan_updated", {"tasks": sess.tasks})
            if pending.get("tool_name") == "email":
                sess.staged_email_attachments = []
                att_list = exec_args.get("attachments") or res.get("attachments") or []
                att_names = ", ".join(
                    str(a.get("filename") or a.get("attachment_id") or "file") for a in att_list
                )
                att_line = f"\n**Attachments ({len(att_list)}):** {att_names}\n" if att_list else ""
                self._finalize_assistant_message(
                    sess,
                    f"Approved email **{res.get('status')}** via `{res.get('provider')}` to `{exec_args.get('to')}`.\n\n"
                    f"**Subject:** {exec_args.get('subject')}\n"
                    f"{att_line}\n"
                    f"```text\n{exec_args.get('body')}\n```\n\n{res.get('confirmation', '')}".strip(),
                )
            else:
                self._finalize_assistant_message(
                    sess,
                    f"Approved `{pending['category']}` executed successfully:\n\n"
                    f"```json\n{json.dumps(res, indent=2, default=str)}\n```",
                )
        except Exception as exc:
            for t in sess.tasks:
                if t.get("status") in ("blocked", "in_progress"):
                    t["status"] = "failed"
            sess.status = "failed"
            self._emit(sess, "plan_updated", {"tasks": sess.tasks})
            self._finalize_assistant_message(sess, f"Approved action failed: {exc}")
        return sess

    def read_project_file(self, session_id: str, rel_path: str) -> str:
        sess = self.get_session(session_id)
        if not sess:
            raise KeyError(f"Session '{session_id}' not found.")
        proj_rel = (sess.generated_project or {}).get("workspace_rel") or sess.session_id
        fs = self.registry.get("filesystem")
        res = fs.run({"operation": "read_file", "path": rel_path, "workspace": proj_rel})
        return str(res.get("content") or "")

    def _finalize_assistant_message(self, sess: AgentSession, content: str) -> None:
        msg = {
            "id": f"msg_{uuid.uuid4().hex[:8]}",
            "role": "assistant",
            "content": content,
            "timestamp": _iso_now(),
        }
        sess.messages.append(msg)
        self.memory.append_message(sess.session_id, "assistant", content)
        self.auditor.log(
            sess.session_id, {"type": "assistant_message", "length": len(content)}, actor="agent"
        )
        # Stream content deltas cleanly for SSE subscribers
        for i in range(0, len(content), 64):
            self._emit(sess, "assistant_delta", {"delta": content[i : i + 64]})
        self._emit(sess, "turn_complete", {"status": sess.status, "message": msg})
        self._save()


autonomous_engine = AutonomousAgentEngine()

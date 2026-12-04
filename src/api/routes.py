"""
Workflow trigger, status, data-inspection, automations, SWE-agent, and auth endpoints.
"""
from __future__ import annotations

import base64
import json
import secrets
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Body, Header, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from src.agents.autonomous import autonomous_engine
from src.agents.specialized.dots_railway import dots_railway_manager, search_stations
from src.agents.specialized.swe_agent import swe_manager
from src.api.auth import (
    CSRF_COOKIE_NAME,
    SESSION_COOKIE_NAME,
    user_manager,
)
from src.governance.approval_gate import (
    ApprovalRequiredError,
    SandboxViolationError,
    approval_gate,
)
from src.llm.gateway import ModelGateway
from src.llm.providers import llm_settings_store
from src.mcp.client import MCPError, mcp_manager
from src.mcp.server import create_mcp_server
from src.observability.audit_logger import audit_logger
from src.orchestrator.engine import WorkflowEngine
from src.orchestrator.graph import TaskGraph
from src.orchestrator.scheduler import AutomationScheduler
from src.rag.pipeline import rag_pipeline
from src.tools.connectors.crm_connector import DEFAULT_STORE_PATH as CRM_PATH
from src.tools.connectors.db_connector import DEFAULT_DB_PATH
from src.tools.connectors.mail_connector import (
    DEFAULT_OUTBOX_PATH,
    EmailDeliveryError,
    MailConnector,
    validate_email_address,
)
from src.tools.connectors.sheets_connector import DEFAULT_WORKBOOK_PATH

router = APIRouter()

# One engine per server process
engine = WorkflowEngine()

# Scheduler for recurring automation tasks
scheduler = AutomationScheduler(run_fn=engine.run)

# Built-in HTTP MCP Server instance
mcp_server = create_mcp_server()


class RunRequest(BaseModel):
    goal: str
    recipient_email: Optional[str] = None


class EmailSendRequest(BaseModel):
    to: str
    subject: str = "Notification from AGEN-X"
    body: str = ""


class AutomationRequest(BaseModel):
    goal: str
    interval_seconds: int


class AutomationEnabledRequest(BaseModel):
    enabled: bool


class SweResolveRequest(BaseModel):
    issue_url: str
    github_token: Optional[str] = None
    base_branch: Optional[str] = None
    run_tests: bool = True
    auto_pr: bool = True
    require_approval: bool = False
    background: bool = True


class SweUserCheckRequest(BaseModel):
    github_token: Optional[str] = None


class SweApproveRequest(BaseModel):
    auto_merge: bool = True


class SweRejectRequest(BaseModel):
    reason: Optional[str] = "Rejected by human reviewer"


class LoginRequest(BaseModel):
    email: str
    password: str


class SignupRequest(BaseModel):
    name: Optional[str] = None
    email: str
    password: str


# ---------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------

def _current_session_user(request: Request) -> Optional[Dict[str, Any]]:
    token = request.cookies.get(SESSION_COOKIE_NAME)
    return user_manager.verify_session_token(token)


def _set_auth_cookies(response: Response, user: Dict[str, Any]) -> None:
    session_token = user_manager.create_session_token(user)
    csrf_token = secrets.token_hex(24)
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=session_token,
        httponly=True,
        samesite="lax",
    )
    response.set_cookie(
        key=CSRF_COOKIE_NAME,
        value=csrf_token,
        httponly=False,
        samesite="lax",
    )


def _graph_payload(graph: TaskGraph) -> Dict[str, Any]:
    tasks = []
    for task in graph.topological_order():
        tasks.append(
            {
                **task.to_dict(),
                "result": task.result,
                "error": task.error,
                "attempts": task.attempts,
            }
        )
    return {"goal": graph.goal, "tasks": tasks, "mermaid": graph.render_mermaid()}


def _email_delivery_summary(graph: TaskGraph) -> Optional[Dict[str, Any]]:
    email_tasks = [t for t in graph.tasks.values() if t.tool_name == "email"]
    if not email_tasks:
        return None
    last = email_tasks[-1]
    if last.status.value == "succeeded" and isinstance(last.result, dict):
        return {
            "status": last.result.get("status", "sent"),
            "to": last.result.get("to"),
            "provider": last.result.get("provider"),
            "message": last.result.get("confirmation"),
        }
    return {
        "status": "failed",
        "to": (last.tool_args or {}).get("to"),
        "error": last.error or "Email task did not complete.",
    }


def _state_payload(state) -> Dict[str, Any]:
    payload: Dict[str, Any] = {
        "run_id": state.run_id,
        "goal": state.goal,
        "created_at": state.created_at.isoformat(),
        "replan_attempts": state.replan_attempts,
        "log": state.log,
        "verification": {
            "passed": state.verification.passed,
            "issues": state.verification.issues,
        },
        "graph": _graph_payload(state.graph),
    }
    email_summary = _email_delivery_summary(state.graph)
    if email_summary is not None:
        payload["email_delivery"] = email_summary
    return payload


def _automation_payload(automation) -> Dict[str, Any]:
    return {**automation.to_dict()}


# ---------------------------------------------------------------------
# Core Workflow Runs & Direct Email Endpoint
# ---------------------------------------------------------------------

@router.post("/runs")
def create_run(req: RunRequest, request: Request) -> Dict[str, Any]:
    if not req.goal or not req.goal.strip():
        raise HTTPException(status_code=400, detail="goal must not be empty.")

    context: Dict[str, Any] = {}
    if req.recipient_email and req.recipient_email.strip():
        try:
            context["recipient_email"] = validate_email_address(req.recipient_email)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    else:
        session_user = _current_session_user(request)
        if session_user and session_user.get("email"):
            context["user_email"] = session_user["email"]

    try:
        state = engine.run(req.goal.strip(), context=context or None)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Run failed: {e}") from e
    return _state_payload(state)


@router.post("/email/send")
def send_email_direct(req: EmailSendRequest) -> Dict[str, Any]:
    """Direct validated email endpoint returning explicit delivery or failure status."""
    mail_tool = MailConnector()
    try:
        result = mail_tool.run(
            {"to": req.to, "subject": req.subject, "body": req.body}
        )
        return {"ok": True, **result}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except EmailDeliveryError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.get("/runs")
def list_runs() -> Dict[str, Any]:
    run_ids = engine.state_store.list_run_ids()
    runs = [_state_payload(engine.state_store.load(rid)) for rid in run_ids]
    runs.sort(key=lambda r: r["created_at"], reverse=True)
    return {"runs": runs}


@router.get("/runs/{run_id}")
def get_run(run_id: str) -> Dict[str, Any]:
    state = engine.state_store.load(run_id)
    if state is None:
        raise HTTPException(status_code=404, detail=f"No run with id '{run_id}'.")
    return _state_payload(state)


@router.get("/tools")
def list_tools() -> Dict[str, Any]:
    reg = autonomous_engine.registry
    details = []
    for name in reg.list_available():
        tool = reg.get(name)
        details.append(
            {
                "name": name,
                "input_fields": tool.schema.input_fields,
                "output_fields": tool.schema.output_fields,
                "status": "CONNECTED",
            }
        )
    return {"tools": list(engine.executor.tools.keys()), "details": details}


@router.get("/health")
def health_check() -> Dict[str, Any]:
    return {"status": "healthy", "service": "AGEN-X Autonomous AI"}


# ---------------------------------------------------------------------
# Autonomous Antigravity Agent Endpoints (Chat, Plan/Execute/Observe/Revise, SSE)
# ---------------------------------------------------------------------

class AgentSessionCreateRequest(BaseModel):
    title: Optional[str] = "New Agent Session"


class AgentMessageRequest(BaseModel):
    message: str
    auto_approve_categories: Optional[List[str]] = None
    background: bool = True


class AgentApprovalRequest(BaseModel):
    approved: bool


class LLMSettingsUpdateRequest(BaseModel):
    active_provider: Optional[str] = None
    model: Optional[str] = None
    ollama_base_url: Optional[str] = None
    vllm_base_url: Optional[str] = None
    hermes_base_url: Optional[str] = None
    hermes_model: Optional[str] = None
    openai_base_url: Optional[str] = None
    openai_model: Optional[str] = None
    anthropic_model: Optional[str] = None
    allow_cloud_fallback: Optional[bool] = None
    temperature: Optional[float] = None
    max_tokens: Optional[int] = None
    openai_api_key: Optional[str] = None
    hermes_api_key: Optional[str] = None
    anthropic_api_key: Optional[str] = None
    rag_embedding_provider: Optional[str] = None
    rag_embedding_model: Optional[str] = None
    rag_vision_provider: Optional[str] = None
    rag_vision_model: Optional[str] = None
    rag_rerank_enabled: Optional[bool] = None
    rag_rerank_model: Optional[str] = None


@router.get("/agent/sessions")
def agent_list_sessions() -> Dict[str, Any]:
    return {"sessions": autonomous_engine.list_sessions()}


@router.post("/agent/sessions")
def agent_create_session(req: AgentSessionCreateRequest, request: Request) -> Dict[str, Any]:
    user = _current_session_user(request)
    sess = autonomous_engine.create_session(
        title=req.title or "New Agent Session",
        user_email=(user or {}).get("email"),
    )
    return sess.to_dict()


@router.get("/agent/sessions/{session_id}")
def agent_get_session(session_id: str) -> Dict[str, Any]:
    sess = autonomous_engine.get_session(session_id)
    if not sess:
        raise HTTPException(status_code=404, detail=f"Session '{session_id}' not found.")
    return sess.to_dict()


@router.post("/agent/sessions/{session_id}/message")
def agent_send_message(
    session_id: str, req: AgentMessageRequest, request: Request
) -> Dict[str, Any]:
    user = _current_session_user(request)
    try:
        sess = autonomous_engine.run_message(
            session_id=session_id,
            message=req.message,
            user_email=(user or {}).get("email"),
            auto_approve_categories=set(req.auto_approve_categories)
            if req.auto_approve_categories
            else None,
            background=req.background,
        )
        return sess.to_dict()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/agent/sessions/{session_id}/approve")
def agent_approve_action(session_id: str, req: AgentApprovalRequest) -> Dict[str, Any]:
    try:
        sess = autonomous_engine.approve_pending_action(session_id, approved=req.approved)
        return sess.to_dict()
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/agent/sessions/{session_id}/files")
def agent_read_project_file(session_id: str, path: str = Query(...)) -> Dict[str, Any]:
    try:
        content = autonomous_engine.read_project_file(session_id, path)
        return {"path": path, "content": content}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/agent/sessions/{session_id}/stream")
def agent_stream_session(session_id: str, since_id: int = Query(default=0)):
    sess = autonomous_engine.get_session(session_id)
    if not sess:
        raise HTTPException(status_code=404, detail=f"Session '{session_id}' not found.")

    def event_stream():
        cursor = since_id
        deadline = time.time() + 60.0
        while time.time() < deadline:
            events = [e for e in sess.events if e["id"] > cursor]
            for ev in events:
                cursor = ev["id"]
                yield f"event: {ev['type']}\ndata: {json.dumps(ev['data'])}\n\n"
                if ev["type"] in ("turn_complete", "approval_required", "error"):
                    return
            if sess.status in ("completed", "failed", "awaiting_approval") and not events:
                yield f"event: status\ndata: {json.dumps({'status': sess.status})}\n\n"
                return
            time.sleep(0.25)

    return StreamingResponse(event_stream(), media_type="text/event-stream")


# ---------------------------------------------------------------------
# Pluggable LLM Settings & Audit Log Endpoints
# ---------------------------------------------------------------------

@router.get("/settings/llm")
def get_llm_settings() -> Dict[str, Any]:
    return llm_settings_store.get().to_public_dict()


@router.put("/settings/llm")
def update_llm_settings(req: LLMSettingsUpdateRequest) -> Dict[str, Any]:
    try:
        updated = llm_settings_store.update(req.model_dump(exclude_none=True))
        return updated.to_public_dict()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/settings/llm/test")
def test_llm_connection() -> Dict[str, Any]:
    gw = ModelGateway(role="planner")
    try:
        resp = gw.complete(system="Respond with OK", user="ping", max_tokens=8)
        return {"connected": True, "reply": resp.text, "backend": (resp.raw or {}).get("backend"), "model": (resp.raw or {}).get("model")}
    except Exception as exc:
        return {"connected": False, "error": str(exc)}


@router.get("/audit")
def get_audit_log(run_id: Optional[str] = Query(default=None), limit: int = Query(default=100)) -> Dict[str, Any]:
    return {
        "integrity_ok": audit_logger.verify_integrity(),
        "entries": audit_logger.read_logs(run_id=run_id, limit=min(max(limit, 1), 500)),
    }


# ---------------------------------------------------------------------
# Per-User Authentication Endpoints
# ---------------------------------------------------------------------

@router.get("/auth/me")
def auth_me(request: Request) -> Dict[str, Any]:
    user = _current_session_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Not authenticated.")
    return {"user": user, "authenticated": True}


@router.post("/auth/login")
def auth_login(req: LoginRequest, response: Response) -> Dict[str, Any]:
    try:
        user = user_manager.login(req.email, req.password)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc

    _set_auth_cookies(response, user)
    return {"user": user, "authenticated": True}


@router.post("/auth/signup")
def auth_signup(req: SignupRequest, response: Response) -> Dict[str, Any]:
    try:
        user = user_manager.signup(req.name, req.email, req.password)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    _set_auth_cookies(response, user)
    return {"user": user, "authenticated": True}


@router.post("/auth/logout")
def auth_logout(response: Response) -> Dict[str, Any]:
    response.delete_cookie(SESSION_COOKIE_NAME)
    response.delete_cookie(CSRF_COOKIE_NAME)
    return {"authenticated": False, "message": "Logged out successfully."}


# ---------------------------------------------------------------------
# Autonomous SWE Agent Endpoints
# ---------------------------------------------------------------------

@router.get("/swe/user")
def swe_check_user_get(x_github_token: Optional[str] = Header(default=None)) -> Dict[str, Any]:
    return swe_manager.check_github_user(x_github_token)


@router.post("/swe/user")
def swe_check_user_post(
    req: SweUserCheckRequest,
    x_github_token: Optional[str] = Header(default=None),
) -> Dict[str, Any]:
    return swe_manager.check_github_user(req.github_token or x_github_token)


@router.post("/swe/resolve")
def swe_resolve(
    req: SweResolveRequest,
    x_github_token: Optional[str] = Header(default=None),
) -> Dict[str, Any]:
    try:
        run = swe_manager.start_resolution(
            issue_url=req.issue_url,
            github_token=req.github_token or x_github_token,
            base_branch=req.base_branch,
            run_tests=req.run_tests,
            auto_pr=req.auto_pr,
            require_approval=req.require_approval,
            background=req.background,
        )
        return run.to_dict()
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


@router.get("/swe/runs")
def swe_list_runs() -> Dict[str, Any]:
    return {"runs": swe_manager.list_runs()}


@router.get("/swe/runs/{run_id}")
def swe_get_run(run_id: str) -> Dict[str, Any]:
    run = swe_manager.get_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail=f"SWE run '{run_id}' not found.")
    return run.to_dict()


@router.post("/swe/runs/{run_id}/approve")
def swe_approve(run_id: str, req: SweApproveRequest) -> Dict[str, Any]:
    try:
        run = swe_manager.approve_run(run_id, auto_merge=req.auto_merge)
        return run.to_dict()
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@router.post("/swe/runs/{run_id}/reject")
def swe_reject(run_id: str, req: SweRejectRequest) -> Dict[str, Any]:
    try:
        run = swe_manager.reject_run(run_id, reason=req.reason or "Rejected by human reviewer")
        return run.to_dict()
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@router.post("/swe/runs/{run_id}/merge")
def swe_merge_pr(run_id: str) -> Dict[str, Any]:
    try:
        run = swe_manager.merge_pr(run_id)
        return run.to_dict()
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


# ---------------------------------------------------------------------
# Automations (Scheduled Workflows)
# ---------------------------------------------------------------------

@router.post("/automations")
def create_automation(req: AutomationRequest) -> Dict[str, Any]:
    try:
        automation = scheduler.create(req.goal, req.interval_seconds)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    return _automation_payload(automation)


@router.get("/automations")
def list_automations() -> Dict[str, Any]:
    return {"automations": [_automation_payload(a) for a in scheduler.list()]}


@router.patch("/automations/{automation_id}")
def set_automation_enabled(automation_id: str, req: AutomationEnabledRequest) -> Dict[str, Any]:
    try:
        automation = scheduler.set_enabled(automation_id, req.enabled)
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    return _automation_payload(automation)


@router.delete("/automations/{automation_id}")
def delete_automation(automation_id: str) -> Dict[str, Any]:
    scheduler.delete(automation_id)
    return {"deleted": automation_id}


@router.post("/automations/{automation_id}/run_now")
def run_automation_now(automation_id: str) -> Dict[str, Any]:
    try:
        automation = scheduler.run_now(automation_id)
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    return _automation_payload(automation)


# ---------------------------------------------------------------------
# Data Inspectors (Real side effects)
# ---------------------------------------------------------------------

@router.get("/data/invoices")
def get_invoices() -> Dict[str, Any]:
    if not Path(DEFAULT_DB_PATH).exists():
        return {"rows": []}
    conn = sqlite3.connect(DEFAULT_DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        rows = [dict(r) for r in conn.execute("SELECT * FROM invoices ORDER BY id")]
    finally:
        conn.close()
    return {"rows": rows}


@router.get("/data/crm")
def get_crm() -> Dict[str, Any]:
    if not Path(CRM_PATH).exists():
        return {"contact": [], "deal": []}
    with open(CRM_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


@router.get("/data/outbox")
def get_outbox() -> Dict[str, Any]:
    path = Path(DEFAULT_OUTBOX_PATH)
    if not path.exists():
        return {"messages": []}
    messages: List[Dict[str, Any]] = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                messages.append(json.loads(line))
    messages.reverse()
    return {"messages": messages}


@router.get("/data/workbook")
def get_workbook() -> Dict[str, Any]:
    path = Path(DEFAULT_WORKBOOK_PATH)
    if not path.exists():
        return {"sheets": {}}
    from openpyxl import load_workbook

    wb = load_workbook(path, data_only=True)
    sheets: Dict[str, Any] = {}
    for name in wb.sheetnames:
        ws = wb[name]
        rows = [[cell for cell in row] for row in ws.iter_rows(values_only=True)]
        sheets[name] = rows
    return {"sheets": sheets}


# ---------------------------------------------------------------------
# Multimodal & Multi-Model RAG Endpoints
# ---------------------------------------------------------------------

class RagIngestRequest(BaseModel):
    filename: Optional[str] = None
    title: Optional[str] = None
    text: Optional[str] = None
    content_base64: Optional[str] = None
    collection: str = "default"
    modality: Optional[str] = None
    caption: Optional[str] = None
    caption_with_vlm: bool = True


class RagQueryRequest(BaseModel):
    question: str
    top_k: int = 5
    modality: str = "all"
    collection: Optional[str] = None
    generate_answer: bool = True
    rerank: Optional[bool] = None
    image_base64: Optional[str] = None


@router.get("/rag/documents")
def rag_list_documents(
    collection: Optional[str] = Query(default=None),
    modality: Optional[str] = Query(default=None),
) -> Dict[str, Any]:
    docs = rag_pipeline.list_documents(collection=collection, modality=modality)
    return {"stats": rag_pipeline.get_stats(), "documents": docs}


@router.post("/rag/ingest")
def rag_ingest(req: RagIngestRequest) -> Dict[str, Any]:
    try:
        if req.content_base64:
            b64 = req.content_base64
            if "," in b64 and b64.startswith("data:"):
                b64 = b64.split(",", 1)[1]
            raw = base64.b64decode(b64, validate=True)
            if len(raw) > 15 * 1024 * 1024:
                raise ValueError("Uploaded file exceeds 15 MB limit.")
            fname = req.filename or req.title or "upload.bin"
            doc = rag_pipeline.ingest_bytes(
                filename=fname,
                raw_bytes=raw,
                collection=req.collection or "default",
                modality=req.modality,
                caption=req.caption,
                caption_with_vlm=req.caption_with_vlm,
            )
        elif req.text and req.text.strip():
            doc = rag_pipeline.ingest_text(
                text=req.text,
                title=req.title or req.filename or "note.md",
                collection=req.collection or "default",
                modality=req.modality or "text",
                caption=req.caption,
            )
        else:
            raise ValueError("Provide either 'text' or base64-encoded 'content_base64'.")

        audit_logger.log(
            "rag",
            {"type": "rag_ingest", "doc_id": doc["doc_id"], "modality": doc["modality"], "filename": doc["filename"]},
            actor="user",
        )
        return {"ok": True, "document": doc, "stats": rag_pipeline.get_stats()}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/rag/query")
def rag_query(req: RagQueryRequest) -> Dict[str, Any]:
    try:
        result = rag_pipeline.query(
            question=req.question,
            top_k=max(1, min(req.top_k, 20)),
            modality=req.modality or "all",
            collection=req.collection,
            generate_answer=req.generate_answer,
            rerank=req.rerank,
            image_base64=req.image_base64,
        )
        audit_logger.log(
            "rag",
            {"type": "rag_query", "question": req.question[:120], "hits": len(result.get("results") or [])},
            actor="user",
        )
        return result
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"RAG query failed: {exc}") from exc


@router.delete("/rag/documents/{doc_id}")
def rag_delete_document(doc_id: str) -> Dict[str, Any]:
    deleted = rag_pipeline.delete_document(doc_id)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Document '{doc_id}' not found.")
    audit_logger.log("rag", {"type": "rag_delete", "doc_id": doc_id}, actor="user")
    return {"deleted": doc_id, "stats": rag_pipeline.get_stats()}


# ---------------------------------------------------------------------
# Model Context Protocol (MCP) Client & Server Endpoints
# ---------------------------------------------------------------------

class MCPServerCreateRequest(BaseModel):
    name: str
    transport: str = "stdio"
    command: str = ""
    args: Optional[List[str]] = None
    env_vars: Optional[List[str]] = None
    url: str = ""
    header_env_map: Optional[Dict[str, str]] = None
    runtime_headers: Optional[Dict[str, str]] = None
    description: str = ""
    enabled: bool = True


class MCPServerPatchRequest(BaseModel):
    enabled: Optional[bool] = None
    name: Optional[str] = None
    description: Optional[str] = None


class MCPToolCallRequest(BaseModel):
    tool_name: str
    arguments: Optional[Dict[str, Any]] = None
    approve_gated: bool = False


@router.get("/mcp/servers")
def mcp_list_servers() -> Dict[str, Any]:
    return {
        "servers": mcp_manager.list_servers(),
        "tools": mcp_manager.list_all_discovered_tools(),
    }


@router.post("/mcp/servers")
def mcp_add_server(req: MCPServerCreateRequest) -> Dict[str, Any]:
    try:
        cfg = mcp_manager.add_server(
            name=req.name,
            transport=req.transport,
            command=req.command,
            args=req.args,
            env_vars=req.env_vars,
            url=req.url,
            header_env_map=req.header_env_map,
            runtime_headers=req.runtime_headers,
            description=req.description,
            enabled=req.enabled,
        )
        audit_logger.log(
            "mcp",
            {"type": "mcp_server_added", "server_id": cfg.server_id, "transport": cfg.transport},
            actor="user",
        )
        return {"server": cfg.to_public_dict()}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/mcp/servers/builtin")
def mcp_register_builtin() -> Dict[str, Any]:
    cfg = mcp_manager.register_builtin_self_server()
    try:
        cfg = mcp_manager.discover_server(cfg.server_id)
    except Exception:
        pass
    return {"server": cfg.to_public_dict()}


@router.patch("/mcp/servers/{server_id}")
def mcp_patch_server(server_id: str, req: MCPServerPatchRequest) -> Dict[str, Any]:
    try:
        cfg = mcp_manager.update_server(server_id, req.model_dump(exclude_none=True))
        return {"server": cfg.to_public_dict()}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.delete("/mcp/servers/{server_id}")
def mcp_delete_server(server_id: str) -> Dict[str, Any]:
    if not mcp_manager.delete_server(server_id):
        raise HTTPException(status_code=404, detail=f"MCP server '{server_id}' not found.")
    audit_logger.log("mcp", {"type": "mcp_server_deleted", "server_id": server_id}, actor="user")
    return {"deleted": server_id}


@router.post("/mcp/servers/{server_id}/discover")
def mcp_discover_server(server_id: str) -> Dict[str, Any]:
    try:
        cfg = mcp_manager.discover_server(server_id)
        audit_logger.log(
            "mcp",
            {
                "type": "mcp_server_discovered",
                "server_id": server_id,
                "tool_count": len(cfg.discovered_tools),
            },
            actor="user",
        )
        return {"server": cfg.to_public_dict()}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except MCPError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.post("/mcp/servers/{server_id}/call")
def mcp_call_tool(server_id: str, req: MCPToolCallRequest) -> Dict[str, Any]:
    mcp_args = {
        "operation": "call_tool",
        "server_id": server_id,
        "tool_name": req.tool_name,
        "arguments": req.arguments or {},
    }
    try:
        approval_gate.check_or_request(
            run_id=f"mcp_{server_id}",
            tool_name="mcp",
            args=mcp_args,
            auto_approve_categories={"send_email", "delete_file", "delete_data", "force_push", "spend_money"}
            if req.approve_gated
            else None,
        )
        res = mcp_manager.call_tool(
            server_id=server_id,
            tool_name=req.tool_name,
            arguments=req.arguments or {},
        )
        audit_logger.log(
            "mcp",
            {"type": "mcp_client_call", "server_id": server_id, "tool": req.tool_name},
            actor="user",
        )
        return res
    except ApprovalRequiredError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except SandboxViolationError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except MCPError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.get("/mcp/tools")
def mcp_list_all_tools() -> Dict[str, Any]:
    return {"tools": mcp_manager.list_all_discovered_tools()}


@router.get("/mcp/server/info")
def mcp_server_info(request: Request) -> Dict[str, Any]:
    base_url = str(request.base_url).rstrip("/")
    repo_root = str(Path(__file__).resolve().parents[2])
    return {
        "server_name": "agenx-mcp-server",
        "protocol_version": "2024-11-05",
        "exposed_tools": mcp_server.list_tools(),
        "exposed_resources": mcp_server.list_resources(),
        "stdio_config": {
            "mcpServers": {
                "agenx": {
                    "command": sys.executable,
                    "args": ["-m", "src.mcp.server"],
                    "cwd": repo_root,
                }
            }
        },
        "http_endpoint": f"{base_url}/mcp",
        "api_http_endpoint": f"{base_url}/api/mcp/server",
    }


@router.post("/mcp/server")
def mcp_http_server_rpc(payload: Dict[str, Any] = Body(...)) -> Response:
    resp = mcp_server.handle_message(payload)
    if resp is None:
        return Response(status_code=204)
    return Response(content=json.dumps(resp), media_type="application/json")


# ---------------------------------------------------------------------
# DOTS Railway Booking Agent Endpoints
# ---------------------------------------------------------------------

class RailwayPlanRequest(BaseModel):
    command: str = ""
    origin: Optional[str] = None
    destination: Optional[str] = None
    journey_date: Optional[str] = None
    travel_class: Optional[str] = None
    quota: Optional[str] = None
    preferred_trains: Optional[List[str]] = None
    passengers: Optional[List[Dict[str, Any]]] = None
    payment_mode: Optional[str] = None
    auto_debit: Optional[bool] = None
    max_budget_limit: Optional[float] = None
    confirm_berths_only: Optional[bool] = None
    require_captcha_handoff: bool = True
    execution_mode: str = "sandbox_sim"


class RailwayRealPnrRequest(BaseModel):
    pnr: str
    train_no: str = ""
    train_name: str = ""
    exact_fare: float = 0.0
    berth_status: str = "CNF"
    send_ticket_email: bool = False


class RailwayCompleteDetailsRequest(BaseModel):
    origin: Optional[str] = None
    destination: Optional[str] = None
    journey_date: Optional[str] = None
    travel_class: Optional[str] = None
    passengers: Optional[List[Dict[str, Any]]] = None
    payment_mode: Optional[str] = None
    auto_debit: Optional[bool] = None
    max_budget_limit: Optional[float] = None


class RailwayExecuteRequest(BaseModel):
    surge_multiplier: float = 1.0
    skip_captcha_handoff: Optional[bool] = None


class RailwayPaymentRequest(BaseModel):
    approved: bool = True
    send_ticket_email: bool = False


class RailwayVaultUpdateRequest(BaseModel):
    irctc_username_env: Optional[str] = None
    contact_phone: Optional[str] = None
    destination_address: Optional[str] = None
    upi_id: Optional[str] = None
    wallet_balance: Optional[float] = None
    default_payment_mode: Optional[str] = None
    auto_debit: Optional[bool] = None
    max_budget_limit: Optional[float] = None
    confirm_berths_only: Optional[bool] = None
    passengers: Optional[List[Dict[str, Any]]] = None


@router.get("/railway/stations")
def railway_list_stations(q: str = Query(default="")) -> Dict[str, Any]:
    return {"stations": search_stations(q)}


@router.get("/railway/vault")
def railway_get_vault() -> Dict[str, Any]:
    return {"vault": dots_railway_manager.vault.get()}


@router.put("/railway/vault")
def railway_update_vault(req: RailwayVaultUpdateRequest) -> Dict[str, Any]:
    updated = dots_railway_manager.vault.update(req.model_dump(exclude_none=True))
    return {"vault": updated}


@router.get("/railway/bookings")
def railway_list_bookings() -> Dict[str, Any]:
    return {"bookings": dots_railway_manager.list_bookings()}


@router.get("/railway/bookings/{booking_id}")
def railway_get_booking(booking_id: str) -> Dict[str, Any]:
    job = dots_railway_manager.get_booking(booking_id)
    if not job:
        raise HTTPException(status_code=404, detail=f"Booking '{booking_id}' not found.")
    return {"booking": job.to_dict()}


@router.post("/railway/bookings")
def railway_create_booking(req: RailwayPlanRequest, request: Request) -> Dict[str, Any]:
    user = _current_session_user(request)
    try:
        job = dots_railway_manager.plan_and_create(
            command=req.command,
            origin=req.origin,
            destination=req.destination,
            journey_date=req.journey_date,
            travel_class=req.travel_class,
            quota=req.quota,
            preferred_trains=req.preferred_trains,
            passengers=req.passengers,
            payment_mode=req.payment_mode,
            auto_debit=req.auto_debit,
            max_budget_limit=req.max_budget_limit,
            confirm_berths_only=req.confirm_berths_only,
            require_captcha_handoff=req.require_captcha_handoff,
            execution_mode=req.execution_mode,
            user_email=(user or {}).get("email"),
        )
        return {"booking": job.to_dict()}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/railway/bookings/{booking_id}/complete-details")
def railway_complete_details(booking_id: str, req: RailwayCompleteDetailsRequest) -> Dict[str, Any]:
    try:
        job = dots_railway_manager.complete_details(booking_id, req.model_dump(exclude_none=True))
        return {"booking": job.to_dict()}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/railway/bookings/{booking_id}/pre-warm")
def railway_pre_warm(booking_id: str) -> Dict[str, Any]:
    try:
        job = dots_railway_manager.pre_warm(booking_id)
        return {"booking": job.to_dict()}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/railway/bookings/{booking_id}/execute")
def railway_execute(booking_id: str, req: RailwayExecuteRequest = Body(default=RailwayExecuteRequest())) -> Dict[str, Any]:
    try:
        job = dots_railway_manager.execute_booking_window(
            booking_id,
            surge_multiplier=req.surge_multiplier,
            skip_captcha_handoff=req.skip_captcha_handoff,
        )
        return {"booking": job.to_dict()}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/railway/bookings/{booking_id}/captcha")
def railway_confirm_captcha(booking_id: str) -> Dict[str, Any]:
    try:
        job = dots_railway_manager.complete_captcha_handoff(booking_id)
        return {"booking": job.to_dict()}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/railway/bookings/{booking_id}/payment")
def railway_authorize_payment(
    booking_id: str, req: RailwayPaymentRequest, request: Request
) -> Dict[str, Any]:
    try:
        job = dots_railway_manager.authorize_payment(booking_id, approved=req.approved)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    email_status = None
    if req.send_ticket_email and job.status == "CONFIRMED":
        user = _current_session_user(request)
        to_email = job.user_email or (user or {}).get("email")
        if to_email:
            try:
                mailer = MailConnector()
                email_status = mailer.run(
                    {
                        "to": to_email,
                        "subject": f"IRCTC Tatkal Confirmed — PNR {job.pnr} ({job.origin_code}->{job.destination_code})",
                        "body": json.dumps(job.ticket_summary, indent=2),
                    }
                )
            except Exception as exc:
                email_status = {"status": "failed", "error": str(exc)}
    return {"booking": job.to_dict(), **({"email_status": email_status} if email_status else {})}


@router.post("/railway/bookings/{booking_id}/cancel")
def railway_cancel_booking(booking_id: str) -> Dict[str, Any]:
    try:
        job = dots_railway_manager.cancel_booking(booking_id)
        return {"booking": job.to_dict()}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/railway/bookings/{booking_id}/live-handoff")
def railway_prepare_live_handoff(booking_id: str) -> Dict[str, Any]:
    try:
        job = dots_railway_manager.prepare_live_handoff(booking_id)
        return {"booking": job.to_dict()}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/railway/bookings/{booking_id}/confirm-real-pnr")
def railway_confirm_real_pnr(
    booking_id: str, req: RailwayRealPnrRequest, request: Request
) -> Dict[str, Any]:
    try:
        job = dots_railway_manager.confirm_real_pnr(
            booking_id=booking_id,
            pnr=req.pnr,
            train_no=req.train_no,
            train_name=req.train_name,
            exact_fare=req.exact_fare,
            berth_status=req.berth_status,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    email_status = None
    if req.send_ticket_email and job.status == "CONFIRMED":
        user = _current_session_user(request)
        to_email = job.user_email or (user or {}).get("email")
        if to_email:
            try:
                mailer = MailConnector()
                email_status = mailer.run(
                    {
                        "to": to_email,
                        "subject": f"IRCTC Official PNR {job.pnr} ({job.origin_code}->{job.destination_code})",
                        "body": json.dumps(job.ticket_summary, indent=2),
                    }
                )
            except Exception as exc:
                email_status = {"status": "failed", "error": str(exc)}
    return {"booking": job.to_dict(), **({"email_status": email_status} if email_status else {})}

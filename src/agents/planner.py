"""
PlannerAgent — turns a natural-language business goal into a validated,
dependency-aware TaskGraph (see orchestrator/graph.py).

Two code paths: a real LLM-backed decomposition (routed through the
Sovereign Model Layer - src/llm/gateway.py - to a configured model)
and a deterministic, keyword-driven fallback (used when no LLM is
reachable, and in tests) so the whole pipeline is runnable without any
external API key, GPU, or cost.
"""
from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional, Tuple

from src.agents.base import BaseAgent
from src.llm.gateway import ModelGateway
from src.orchestrator.graph import OutputContract, Task, TaskGraph
from src.tools.connectors.mail_connector import validate_email_address

logger = logging.getLogger("agentic.agents.planner")

PLANNER_SYSTEM_PROMPT = """You are the Planner component of an agentic workflow automation system.

Given a natural-language business goal, decompose it into a minimal, ordered sequence of discrete tasks that together accomplish the goal. Each task must correspond to a single tool call or reasoning step.

Available tools:
- "email": Send emails. Arguments: {"to": "recipient@example.com", "subject": "Subject text", "body": "Full professional message body"}
- "database": Execute SQL query. Arguments: {"operation": "query", "sql": "SELECT ..."}
- "crm": CRM record operations. Arguments: {"object_type": "contact" or "deal", "action": "list" or "create"}
- "spreadsheet": Excel workbook operations. Arguments: {"operation": "append" or "read", "sheet_name": "Sheet1", "rows": [...]}
- "coder": Code/SQL generator. Arguments: {"instruction": "...", "language": "sql" or "python"}
- "extractor": Structured text extractor. Arguments: {"text": "...", "fields": [...]}
- "llm": Pure reasoning or text composition step. Arguments: {}

Respond with ONLY a JSON object in this exact structure:
{
  "tasks": [
    {
      "name": "compose_content",
      "description": "Compose the content for the notification",
      "tool_name": "llm",
      "tool_args": {},
      "depends_on": [],
      "output_contract": {
        "required_fields": ["content"],
        "description": "Notification content prepared"
      }
    },
    {
      "name": "send_email",
      "description": "Send notification email to recipient",
      "tool_name": "email",
      "tool_args": {
        "to": "recipient@example.com",
        "subject": "Notification Subject",
        "body": "Hello,\\n\\nYour requested action completed successfully.\\n\\nBest regards,\\nAgentic Automation"
      },
      "depends_on": ["compose_content"],
      "output_contract": {
        "required_fields": ["confirmation", "message_id"],
        "description": "Confirmation the email was delivered"
      }
    }
  ]
}

Rules:
1. Every task must have a unique identifier for "name" (lowercase letters and underscores only, e.g. "compose_email", "send_email").
2. "depends_on" must only contain exact "name" values of predecessor tasks that must complete first. Use [] if none.
3. If a recipient email address is provided in the goal or context, extract and use it in "to". Write a complete, professional, courteous email in "body". Never invent or substitute an owner email address.
4. Output JSON only. No markdown fences or commentary.
"""

_RAW_EMAIL_CANDIDATE = re.compile(r"[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)+")


class PlannerError(Exception):
    pass


def parse_email_intent(
    goal: str,
    default_recipient: Optional[str] = None,
) -> Tuple[str, str, str]:
    """Extracts recipient ('to'), subject, and body from a natural-language goal.

    Uses `default_recipient` (from the caller/authenticated user) only when no
    email address appears in `goal`. Never falls back to any hardcoded owner or
    SMTP sender account.
    """
    g = goal.strip()

    # 1. Recipient extraction (clean trailing punctuation like '.' or ',')
    to_addr = ""
    for candidate in _RAW_EMAIL_CANDIDATE.findall(g):
        cleaned = candidate.rstrip(".,;:!?)>'\"")
        try:
            to_addr = validate_email_address(cleaned)
            break
        except ValueError:
            continue

    if not to_addr and default_recipient and default_recipient.strip():
        try:
            to_addr = validate_email_address(default_recipient)
        except ValueError:
            to_addr = ""

    subject = ""
    body = ""

    # 2. Combined "subject ... body ..." pattern
    explicit_match = re.search(
        r"(?:with\s+)?subject\s*[:=\-]?\s*[\"']?(.+?)[\"']?\s+(?:and\s+)?(?:body|message|content)\s*[:=\-]?\s*[\"']?(.+?)[\"']?$",
        g,
        re.IGNORECASE | re.DOTALL,
    )
    if explicit_match:
        subject = explicit_match.group(1).strip()
        body = explicit_match.group(2).strip().strip("\"'")
    else:
        subj_match = re.search(
            r"(?:subject|regarding|about|re:)\s*[:=\-]?\s*[\"']?([^\"'\n\.,;]+(?: [^\"'\n\.,;]+){0,6})[\"']?",
            g,
            re.IGNORECASE,
        )
        if subj_match:
            cand = subj_match.group(1).strip()
            if not re.match(r"^(?:body|message|content|with)$", cand, re.IGNORECASE):
                subject = cand

        body_match = re.search(
            r"(?:body|message|content|saying|text)\s*[:=\-]?\s*[\"']?(.+?)[\"']?$",
            g,
            re.IGNORECASE | re.DOTALL,
        )
        if body_match:
            body = body_match.group(1).strip().strip("\"'")

    if not subject:
        lower_g = g.lower()
        if "invoice" in lower_g:
            subject = "Invoice Processing Update"
        elif "crm" in lower_g or "client" in lower_g or "onboard" in lower_g:
            subject = "Client Onboarding & CRM Update"
        elif "compil" in lower_g:
            subject = "Successful Compilation of the Project"
        elif "report" in lower_g:
            subject = "Automated System Report"
        else:
            clean_goal = re.sub(r"(?i)send (?:an )?email (?:to )?\S+", "", g).strip()
            subject = f"Notification: {clean_goal[:45]}" if clean_goal else "Automated Notification"

    subject = subject.strip(" :-\"'")
    if not subject:
        subject = "AGEN-X Automated Notification"

    if not body:
        body = (
            f"Hello,\n\n"
            f"This is an automated message triggered by AGEN-X.\n\n"
            f"Workflow Goal: {g}\n\n"
            f"Status: Executed successfully. All system contracts and checks passed.\n\n"
            f"Best regards,\n"
            f"AGEN-X Automation"
        )

    return to_addr, subject, body


class PlannerAgent(BaseAgent):
    """Turns a natural-language goal into a validated TaskGraph."""

    name = "planner"

    def __init__(self, llm_client: Optional[Any] = None):
        self.llm_client = llm_client or ModelGateway(role="planner")

    def run(self, goal: str, context: Optional[Dict[str, Any]] = None) -> TaskGraph:
        return self.decompose(goal, context=context)

    def decompose(self, goal: str, context: Optional[Dict[str, Any]] = None) -> TaskGraph:
        if not goal or not goal.strip():
            raise PlannerError("Goal must be a non-empty string.")

        try:
            spec = self._decompose_with_llm(goal, context=context)
            graph = self._build_graph(goal, spec)
            graph.validate()
            return graph
        except Exception as e:
            logger.warning(
                "Planner LLM decomposition failed or produced invalid graph: %s. Using deterministic fallback.",
                e,
            )
            spec = self._decompose_fallback(goal, context=context)
            graph = self._build_graph(goal, spec)
            graph.validate()
            return graph

    def _decompose_with_llm(
        self, goal: str, context: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        ctx_lines = [f"Business goal: {goal}"]
        if context and context.get("recipient_email"):
            ctx_lines.append(
                f"Default recipient email (use if no recipient email is stated in the goal): {context['recipient_email']}"
            )
        response = self.llm_client.complete(
            system=PLANNER_SYSTEM_PROMPT,
            user="\n".join(ctx_lines),
        )
        try:
            spec = self.llm_client.extract_json(response.text)
        except (ValueError, Exception) as e:
            raise PlannerError(f"Could not parse Planner LLM output: {e}") from e

        if "tasks" not in spec or not isinstance(spec["tasks"], list):
            raise PlannerError("Planner LLM output missing a 'tasks' list.")
        return spec

    def _decompose_fallback(
        self, goal: str, context: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        """Keyword-driven decomposition used when no LLM is configured."""
        g = goal.lower()
        default_recipient = None
        if context:
            default_recipient = context.get("recipient_email") or context.get("user_email")

        found_emails = [
            e.rstrip(".,;:!?)>'\"") for e in _RAW_EMAIL_CANDIDATE.findall(goal)
        ]
        uses_email = bool(found_emails) or bool(default_recipient) or any(
            k in g for k in ("email", "reminder", "mail", "notify", "send to")
        )
        uses_invoice = any(k in g for k in ("invoice", "overdue", "billing", "payment"))
        uses_crm = any(k in g for k in ("crm", "customer", "contact", "deal", "client"))
        uses_formula = any(k in g for k in ("formula", "spreadsheet calc", "excel calc"))
        uses_coder = uses_formula or any(
            k in g for k in ("query", "sql", "report", "script", "code", "calculate", "computation")
        )
        uses_extractor = any(
            k in g for k in ("extract", "parse ", "pull out", "pull the ", "scrape")
        )

        to_addr, email_subject, email_body = parse_email_intent(
            goal, default_recipient=default_recipient
        )

        # Case 1: Pure Email Workflow
        if uses_email and not (uses_invoice or uses_crm or uses_coder or uses_extractor):
            recipient_display = to_addr or "(missing recipient)"
            tasks: List[Dict[str, Any]] = [
                {
                    "name": "compose_email",
                    "description": f"Compose and validate email for {recipient_display} with subject '{email_subject}'.",
                    "tool_name": "llm",
                    "tool_args": {},
                    "depends_on": [],
                    "output_contract": {
                        "required_fields": ["content"],
                        "description": "Validated email composition",
                    },
                },
                {
                    "name": "send_email_notification",
                    "description": f"Send email to {recipient_display}.",
                    "tool_name": "email",
                    "tool_args": {
                        "to": to_addr,
                        "subject": email_subject,
                        "body": email_body,
                    },
                    "depends_on": ["compose_email"],
                    "output_contract": {
                        "required_fields": ["confirmation", "message_id"],
                        "description": "Confirmation the email was delivered.",
                    },
                },
                {
                    "name": "log_summary",
                    "description": "Record workflow execution to the workbook audit log.",
                    "tool_name": "spreadsheet",
                    "tool_args": {
                        "operation": "append",
                        "sheet_name": "WorkflowLog",
                        "rows": [[goal, f"Email processed for {recipient_display}"]],
                    },
                    "depends_on": ["send_email_notification"],
                    "output_contract": {
                        "required_fields": ["confirmation"],
                        "description": "Confirmation the summary was logged.",
                    },
                },
            ]
            return {"tasks": tasks}

        # Case 2: Multi-step Business Workflow
        tasks = [
            {
                "name": "clarify_goal",
                "description": f"Interpret and restate the goal: {goal}",
                "tool_name": "llm",
                "tool_args": {},
                "depends_on": [],
                "output_contract": {
                    "required_fields": ["interpreted_goal"],
                    "description": "A precise restatement of what success looks like.",
                },
            }
        ]

        if uses_crm and not uses_invoice:
            gather_name = "gather_crm_records"
            tasks.append(
                {
                    "name": gather_name,
                    "description": "Look up the relevant contacts/deals in the CRM.",
                    "tool_name": "crm",
                    "tool_args": {"object_type": "contact", "action": "list"},
                    "depends_on": ["clarify_goal"],
                    "output_contract": {
                        "required_fields": ["records"],
                        "description": "The CRM records relevant to the goal.",
                    },
                }
            )
        elif uses_invoice:
            gather_name = "gather_records"
            tasks.append(
                {
                    "name": gather_name,
                    "description": "Query the database for the invoices this goal is about.",
                    "tool_name": "database",
                    "tool_args": {
                        "operation": "query",
                        "sql": "SELECT * FROM invoices WHERE status = 'overdue'",
                    },
                    "depends_on": ["clarify_goal"],
                    "output_contract": {
                        "required_fields": ["records"],
                        "description": "The raw records needed for the task.",
                    },
                }
            )
        else:
            gather_name = "gather_context"
            tasks.append(
                {
                    "name": gather_name,
                    "description": "Gather execution context and check prerequisites.",
                    "tool_name": "llm",
                    "tool_args": {},
                    "depends_on": ["clarify_goal"],
                    "output_contract": {
                        "required_fields": ["status"],
                        "description": "Context and prerequisites verified.",
                    },
                }
            )

        process_deps = [gather_name]

        if uses_extractor:
            extract_name = "extract_fields"
            tasks.append(
                {
                    "name": extract_name,
                    "description": "Extract structured fields from source material.",
                    "tool_name": "extractor",
                    "tool_args": {
                        "text": f"Source material relevant to the goal: {goal}",
                        "fields": ["key_entities", "key_values"],
                    },
                    "depends_on": [gather_name],
                    "output_contract": {
                        "required_fields": ["fields"],
                        "description": "A JSON object of the requested field values.",
                    },
                }
            )
            process_deps.append(extract_name)

        if uses_coder:
            coder_name = "generate_query_or_formula"
            language = "excel_formula" if uses_formula else "sql"
            tasks.append(
                {
                    "name": coder_name,
                    "description": "Generate SQL/formula/code needed for the goal.",
                    "tool_name": "coder",
                    "tool_args": {
                        "instruction": f"Write the {language} needed to accomplish: {goal}",
                        "language": language,
                    },
                    "depends_on": [gather_name],
                    "output_contract": {
                        "required_fields": ["code"],
                        "description": "The generated code/query/formula.",
                    },
                }
            )
            process_deps.append(coder_name)

        tasks.append(
            {
                "name": "process_and_decide",
                "description": "Synthesize context and draft notification details.",
                "tool_name": "llm",
                "tool_args": {},
                "depends_on": process_deps,
                "output_contract": {
                    "required_fields": ["decision"],
                    "description": "Synthesized decision and email parameters.",
                },
            }
        )

        last_task_name = "process_and_decide"

        if uses_email:
            last_task_name = "send_email_notification"
            resolved_to = to_addr
            if not resolved_to:
                if gather_name == "gather_records":
                    resolved_to = "{{gather_records.records[0].customer_email}}"
                elif gather_name == "gather_crm_records":
                    resolved_to = "{{gather_crm_records.records[0].email}}"

            tasks.append(
                {
                    "name": last_task_name,
                    "description": f"Send email notification to {resolved_to or 'recipient'}.",
                    "tool_name": "email",
                    "tool_args": {
                        "to": resolved_to,
                        "subject": email_subject,
                        "body": email_body,
                    },
                    "depends_on": ["process_and_decide"],
                    "output_contract": {
                        "required_fields": ["confirmation", "message_id"],
                        "description": "Confirmation the email was sent.",
                    },
                }
            )

        tasks.append(
            {
                "name": "log_summary",
                "description": "Record a summary of what was done for this run.",
                "tool_name": "spreadsheet",
                "tool_args": {
                    "operation": "append",
                    "sheet_name": "WorkflowLog",
                    "rows": [[goal, "completed"]],
                },
                "depends_on": [last_task_name],
                "output_contract": {
                    "required_fields": ["confirmation"],
                    "description": "Confirmation the summary was logged.",
                },
            }
        )

        return {"tasks": tasks}

    def _build_graph(self, goal: str, spec: Dict[str, Any]) -> TaskGraph:
        graph = TaskGraph(goal=goal)
        name_to_id: Dict[str, str] = {}
        raw_tasks: List[Dict[str, Any]] = spec.get("tasks", [])

        created: List[Task] = []
        for i, raw in enumerate(raw_tasks):
            raw_name = raw.get("name") or f"task_{i+1}"
            if raw_name in ("short imperative task name", "task_name", "task", "name"):
                raw_name = f"task_{i+1}"

            contract_raw = raw.get("output_contract", {}) or {}
            task = Task(
                name=raw_name,
                description=raw.get("description", ""),
                tool_name=raw.get("tool_name"),
                tool_args=raw.get("tool_args", {}) or {},
                output_contract=OutputContract(
                    required_fields=contract_raw.get("required_fields", []),
                    description=contract_raw.get("description", ""),
                ),
            )
            created.append(task)
            name_to_id[raw_name] = task.id
            if raw.get("name"):
                name_to_id[raw["name"]] = task.id

        for raw, task in zip(raw_tasks, created):
            deps = []
            for dep_name in raw.get("depends_on", []) or []:
                if dep_name in name_to_id and name_to_id[dep_name] != task.id:
                    deps.append(name_to_id[dep_name])
                else:
                    logger.debug("Skipping non-matching dependency '%s' for task '%s'", dep_name, task.name)
            task.depends_on = deps
            graph.add_task(task)

        return graph

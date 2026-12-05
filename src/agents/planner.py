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
3. If a recipient email address is provided in the goal or context, extract and use it in "to". Always compose genuine, thoughtful, full email copy in "subject" and "body" matching the requested tone (e.g., if asked for a good morning wish, leave note, or thank-you message, write the real message text—NEVER echo the raw command string or write robotic "Workflow Goal:" text). Never invent or substitute an owner email address.
4. Output JSON only. No markdown fences or commentary.
"""

_RAW_EMAIL_CANDIDATE = re.compile(r"[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)+")


class PlannerError(Exception):
    pass


def _clean_topic_phrase(goal: str) -> str:
    """Strips boilerplate imperatives and email addresses to get the natural email topic."""
    text = _RAW_EMAIL_CANDIDATE.sub("", goal or "")
    text = re.sub(
        r"^\s*(?:please\s+)?(?:can you\s+|could you\s+)?(?:write|send|compose|draft|create|email|mail)\s+(?:an?\s+)?(?:email|mail|message|note|msg)?\s*(?:about|regarding|for|to|saying)?\s*",
        "",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(r"\s+(?:to|for)\s*$", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s{2,}", " ", text).strip(" .,:;-\"'")
    return text


def _topic_noun_phrase(topic: str) -> str:
    """Converts verb-led prompt topics ('review the resume') into natural noun phrases."""
    t = (topic or "").strip()
    if not t:
        return "an upcoming matter"
    lower = t.lower()
    if lower.startswith("review "):
        obj = t[7:].strip()
        return f"a review of {obj}" if obj else "a review"
    if lower.startswith("check "):
        obj = t[6:].strip()
        return f"a review of {obj}" if obj else "an update check"
    if lower.startswith("discuss "):
        obj = t[8:].strip()
        return f"discussing {obj}" if obj else "our upcoming discussion"
    if lower.startswith("share "):
        obj = t[6:].strip()
        return f"sharing {obj}" if obj else "sharing an update"
    if lower.startswith("send "):
        obj = t[5:].strip()
        return obj or "the requested details"
    return t


def _recipient_salutation(to_addr: str, sender_name: Optional[str] = None) -> str:
    """Derives a courteous recipient name from email local-part cleanly."""
    local = (to_addr or "").split("@", 1)[0]
    first_from_sender = (
        sender_name.strip().split()[0]
        if sender_name and sender_name.strip()
        else ""
    )
    if first_from_sender and len(first_from_sender) >= 2 and local.lower().startswith(first_from_sender.lower()):
        return f"Dear {first_from_sender.capitalize()},"
    raw_parts = [re.sub(r"\d+$", "", p) for p in re.split(r"[._-]+", local)]
    parts = [p for p in raw_parts if p.isalpha() and len(p) >= 2]
    if parts and parts[0].lower() not in {"info", "support", "admin", "hello", "contact", "noreply", "sales", "hr", "team"}:
        return f"Dear {parts[0].capitalize()},"
    return "Hello,"


def _compose_natural_fallback(
    goal: str,
    explicit_subject: str = "",
    to_addr: str = "",
    sender_name: Optional[str] = None,
) -> Tuple[str, str]:
    """Produces full-fledged, multi-paragraph formatted subject and body without echoing raw commands."""
    g_low = (goal or "").lower()
    topic = _clean_topic_phrase(goal)
    salutation = _recipient_salutation(to_addr, sender_name=sender_name)
    sign_name = sender_name.strip() if sender_name and sender_name.strip() else "AGEN-X User"

    if "good morning" in g_low:
        subj = explicit_subject or "Good Morning — Wishing You a Wonderful Day Ahead!"
        greeting = salutation.replace("Hello,", "Good morning,")
        body = (
            f"{greeting}\n\n"
            "I hope this message finds you well and brings a bright, energizing start to your morning. "
            "Wishing you a calm, focused, and rewarding day ahead filled with positive energy and productive moments.\n\n"
            "Please take a moment to enjoy your morning, and may everything on your schedule today unfold smoothly and successfully.\n\n"
            "Looking forward to staying in touch.\n\n"
            f"Warm regards,\n{sign_name}"
        )
        return subj, body

    if "good afternoon" in g_low:
        subj = explicit_subject or "Good Afternoon — Hope Your Day Is Going Great!"
        body = (
            f"{salutation}\n\n"
            "Wishing you a pleasant and productive afternoon! I hope your day has been going smoothly so far "
            "and that the remainder of your afternoon brings steady progress and good cheer.\n\n"
            "Please feel free to reach out whenever you have a moment to connect.\n\n"
            f"Warm regards,\n{sign_name}"
        )
        return subj, body

    if "good evening" in g_low or "good night" in g_low:
        is_night = "good night" in g_low
        subj = explicit_subject or (
            "Good Night — Wishing You a Peaceful Rest"
            if is_night
            else "Good Evening — Hope You Had a Great Day!"
        )
        body = (
            f"{salutation}\n\n"
            + (
                "As the day winds down, I wanted to wish you a peaceful evening and a restful night's sleep ahead. "
                "Hope you get plenty of time to unwind and recharge for a great day tomorrow.\n\n"
                if is_night
                else "I hope you've had a fulfilling and productive day and are now able to unwind and enjoy a relaxing evening ahead.\n\n"
            )
            + "Wishing you all the best.\n\n"
            + f"Warm regards,\n{sign_name}"
        )
        return subj, body

    if any(k in g_low for k in ("resume", "cv", "curriculum vitae", "portfolio")):
        subj = explicit_subject or "Request for Resume Review and Feedback"
        body = (
            f"{salutation}\n\n"
            "I hope you are doing well. I am reaching out to kindly ask if you might have a few minutes to review my resume and share your thoughts.\n\n"
            "In particular, I would deeply appreciate your feedback on the overall structure, clarity of project descriptions, technical skills alignment, "
            "and any suggestions for highlighting measurable impact more effectively. Please feel free to comment on anything that could be tightened or strengthened.\n\n"
            "I have attached the latest version (or can share any additional context needed) at your convenience. "
            "Thank you very much in advance for your time, guidance, and candid feedback.\n\n"
            f"Best regards,\n{sign_name}"
        )
        return subj, body

    if any(k in g_low for k in ("meeting", "schedule", "interview", "call", "sync", "appointment")):
        subj = explicit_subject or "Scheduling a Discussion — Request for Availability"
        noun = _topic_noun_phrase(topic)
        body = (
            f"{salutation}\n\n"
            f"I hope you are having a great week. I am writing to coordinate a brief meeting regarding {noun}.\n\n"
            "During our conversation, I would like to walk through the key priorities, align on next steps, and address any open questions you may have "
            "so we can move forward smoothly.\n\n"
            "Could you please share a couple of time slots that work well for you over the coming days? I am happy to adjust to your schedule.\n\n"
            f"Best regards,\n{sign_name}"
        )
        return subj, body

    if any(k in g_low for k in ("follow up", "follow-up", "followup", "reminder")):
        subj = explicit_subject or "Friendly Follow-Up & Next Steps"
        noun = _topic_noun_phrase(topic)
        body = (
            f"{salutation}\n\n"
            f"I hope this email finds you well. I wanted to follow up politely regarding {noun} and check in on the current status.\n\n"
            "Please let me know if any additional details, clarifications, or supporting materials from my end would be helpful at this stage.\n\n"
            "Thank you for your time and looking forward to hearing from you.\n\n"
            f"Best regards,\n{sign_name}"
        )
        return subj, body

    if "happy birthday" in g_low or "birthday" in g_low:
        subj = explicit_subject or "Happy Birthday — Best Wishes for the Year Ahead!"
        body = (
            f"{salutation}\n\n"
            "Wishing you a very Happy Birthday! May the year ahead bring you wonderful health, joy, "
            "and continued success in everything you pursue.\n\n"
            "I hope you have a memorable celebration surrounded by the people who matter most.\n\n"
            f"Best wishes,\n{sign_name}"
        )
        return subj, body

    if "thank you" in g_low or "thanks" in g_low:
        subj = explicit_subject or "Thank You Very Much!"
        detail = f" for {topic}" if topic and "thank" not in topic.lower() else ""
        body = (
            f"{salutation}\n\n"
            f"I wanted to send a heartfelt note to say thank you{detail}. "
            "Your time, generosity, and support truly made a meaningful difference and are deeply appreciated.\n\n"
            "Please don't hesitate to reach out whenever I can return the favor.\n\n"
            f"Warm regards,\n{sign_name}"
        )
        return subj, body

    if any(k in g_low for k in ("sorry", "apolog")):
        subj = explicit_subject or "Sincere Apologies"
        noun = _topic_noun_phrase(topic)
        body = (
            f"{salutation}\n\n"
            f"I am writing to offer my sincere apologies regarding {noun}. "
            "I truly value your time and patience, and I regret any inconvenience this may have caused.\n\n"
            "Please let me know if there is anything I can do right away to address your concerns and make this right.\n\n"
            f"Best regards,\n{sign_name}"
        )
        return subj, body

    if any(k in g_low for k in ("leave", "sick", "day off")):
        subj = explicit_subject or "Request for Leave"
        body = (
            f"{salutation}\n\n"
            "I am writing to kindly request leave for today due to personal/health reasons. "
            "I have reviewed my active tasks and ensured all urgent deliverables are either completed or smoothly handed over.\n\n"
            "I will remain reachable on phone or email for anything time-critical and will resume full duties promptly upon my return. "
            "Thank you for your understanding and support.\n\n"
            f"Best regards,\n{sign_name}"
        )
        return subj, body

    if "invoice" in g_low:
        subj = explicit_subject or "Invoice Processing & Status Update"
        body = (
            f"{salutation}\n\n"
            "I hope you are doing well. Please find the latest update regarding the pending invoice records for your review.\n\n"
            "Kindly review the figures and let us know if you require a detailed breakdown, payment confirmation, or any supporting documentation.\n\n"
            f"Best regards,\n{sign_name}"
        )
        return subj, body

    if "crm" in g_low or "client" in g_low or "onboard" in g_low:
        subj = explicit_subject or "Client & CRM Update"
        body = (
            f"{salutation}\n\n"
            "I hope your week is going well. I am writing to share that the relevant client and CRM records have been reviewed and updated.\n\n"
            "Please let me know if you need any further adjustments or would like to schedule a quick sync on next steps.\n\n"
            f"Best regards,\n{sign_name}"
        )
        return subj, body

    if "compil" in g_low:
        subj = explicit_subject or "Project Build & Compilation Verification Report"
        body = (
            f"{salutation}\n\n"
            "I am pleased to share that the project build and automated verification suite have completed cleanly with zero errors.\n\n"
            "All updated modules are ready for review and deployment. Please let me know if you would like the full build logs or metrics.\n\n"
            f"Best regards,\n{sign_name}"
        )
        return subj, body

    if "report" in g_low:
        subj = explicit_subject or "Summary Report & Status Update"
        noun = _topic_noun_phrase(topic)
        body = (
            f"{salutation}\n\n"
            f"I hope you are doing well. Please find the latest summary report regarding {noun}.\n\n"
            "Everything has been consolidated for your review, and I would be glad to walk through any findings or prepare additional analysis if needed.\n\n"
            f"Best regards,\n{sign_name}"
        )
        return subj, body

    noun = _topic_noun_phrase(topic)
    raw_subj = topic.rstrip(".!?").title() if topic else "Follow-Up & Update"
    subj = explicit_subject or (raw_subj[:72] if len(raw_subj) >= 3 else "Follow-Up & Update")
    body = (
        f"{salutation}\n\n"
        f"I hope this email finds you well. I am writing to follow up on {noun} and share the details for your consideration.\n\n"
        "If helpful, I would greatly appreciate your feedback and perspective so we can align on any updates, priorities, or next steps moving forward.\n\n"
        "Thank you very much for your time, and please feel free to reply whenever it is convenient for you.\n\n"
        f"Best regards,\n{sign_name}"
    )
    return subj, body


def _extract_email_parts(
    goal: str,
    default_recipient: Optional[str] = None,
    sender_name: Optional[str] = None,
) -> Tuple[str, str, str, bool]:
    """Returns (to_addr, subject, body, has_explicit_body)."""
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
    has_explicit_body = False

    # 2. Combined "subject ... body ..." pattern
    explicit_match = re.search(
        r"(?:with\s+)?subject\s*[:=\-]?\s*[\"']?(.+?)[\"']?\s+(?:and\s+)?(?:body|message|content)\s*[:=\-]?\s*[\"']?(.+?)[\"']?$",
        g,
        re.IGNORECASE | re.DOTALL,
    )
    if explicit_match:
        subject = explicit_match.group(1).strip()
        body = explicit_match.group(2).strip().strip("\"'")
        has_explicit_body = bool(body)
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
            r"(?:with\s+)?(?:body|message|content|saying|text)\s*[:=]\s*[\"']?(.+?)[\"']?$",
            g,
            re.IGNORECASE | re.DOTALL,
        )
        if not body_match:
            # Explicit phrases like "with body ..." or "saying ..." (not bare "write good morning message to x")
            body_match = re.search(
                r"(?:(?:with|and)\s+(?:body|content|text)|saying)\s+[\"']?(.+?)[\"']?$",
                g,
                re.IGNORECASE | re.DOTALL,
            )
        if body_match:
            body = body_match.group(1).strip().strip("\"'")
            has_explicit_body = bool(body)

    subject = subject.strip(" :-\"'")
    if not body:
        fallback_subj, fallback_body = _compose_natural_fallback(
            g, explicit_subject=subject, to_addr=to_addr, sender_name=sender_name
        )
        if not subject:
            subject = fallback_subj
        body = fallback_body
    elif not subject:
        fallback_subj, _ = _compose_natural_fallback(
            g, explicit_subject="", to_addr=to_addr, sender_name=sender_name
        )
        subject = fallback_subj

    return to_addr, subject, body, has_explicit_body


def parse_email_intent(
    goal: str,
    default_recipient: Optional[str] = None,
    sender_name: Optional[str] = None,
) -> Tuple[str, str, str]:
    """Extracts recipient ('to'), subject, and natural email body from a prompt.

    Uses `default_recipient` (from the caller/authenticated user) only when no
    email address appears in `goal`. Never falls back to any hardcoded owner or
    SMTP sender account.
    """
    to_addr, subject, body, _ = _extract_email_parts(
        goal, default_recipient=default_recipient, sender_name=sender_name
    )
    return to_addr, subject, body


def compose_email_with_llm(
    goal: str,
    default_recipient: Optional[str] = None,
    gateway: Optional[Any] = None,
    sender_name: Optional[str] = None,
) -> Tuple[str, str, str]:
    """Uses local Hermes / Planner LLM to draft full-fledged formatted email copy, with natural fallback if offline."""
    to_addr, subject, body, has_explicit_body = _extract_email_parts(
        goal, default_recipient=default_recipient, sender_name=sender_name
    )
    if has_explicit_body:
        return to_addr, subject, body

    gw = gateway or ModelGateway(role="planner")
    sign_off = sender_name.strip() if sender_name and sender_name.strip() else "AGEN-X Assistant"
    system_prompt = (
        "You are an expert email writer. Draft a full-fledged, well-formatted, ready-to-send email that fulfills the user's request.\n"
        "Strict rules:\n"
        "- Include a concise, fitting email Subject line.\n"
        "- Format the Body properly with: (1) a courteous greeting/salutation, (2) 2–3 clear well-written paragraphs appropriate to the tone, and (3) a polite closing & sign-off.\n"
        "- NEVER repeat or echo the user's command words (never write 'Workflow Goal:' or 'This is an automated message').\n"
        "- Respond ONLY with one JSON object: {\"subject\": \"...\", \"body\": \"...\"}"
    )
    user_prompt = (
        f"Instruction: {goal}\n"
        f"Recipient: {to_addr or 'unspecified'}\n"
        f"Suggested sign-off name if helpful: {sign_off}"
    )
    try:
        resp = gw.complete(system=system_prompt, user=user_prompt, max_tokens=500, temperature=0.5)
        parsed = gw.extract_json(resp.text)
        llm_subj = str(parsed.get("subject") or "").strip()
        llm_body = str(parsed.get("body") or "").strip()
        if llm_subj and llm_body:
            return to_addr, llm_subj, llm_body
    except Exception:
        pass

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
            llm_reachable = "no reachable model" not in str(e).lower() and "unavailable" not in type(e).__name__.lower()
            spec = self._decompose_fallback(goal, context=context, use_llm_composer=llm_reachable)
            graph = self._build_graph(goal, spec)
            graph.validate()
            return graph

    def _decompose_with_llm(
        self, goal: str, context: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        ctx_lines = [f"Business goal: {goal}"]
        if context:
            default_rec = context.get("recipient_email") or context.get("user_email")
            if default_rec:
                ctx_lines.append(
                    f"Default recipient email (use ONLY if no recipient email is stated in the goal): {default_rec}"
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
        self,
        goal: str,
        context: Optional[Dict[str, Any]] = None,
        use_llm_composer: bool = False,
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

        if use_llm_composer and uses_email:
            to_addr, email_subject, email_body = compose_email_with_llm(
                goal,
                default_recipient=default_recipient,
                gateway=self.llm_client,
                sender_name=(context or {}).get("user_name"),
            )
        else:
            to_addr, email_subject, email_body = parse_email_intent(
                goal,
                default_recipient=default_recipient,
                sender_name=(context or {}).get("user_name"),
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

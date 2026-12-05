"""
Email connector, registered under tool name "email".

Supports pluggable transactional email backends configured purely via
environment variables (never hardcoded credentials or recipients):
- EMAIL_PROVIDER=smtp     -> Standard SMTP (STARTTLS or SSL)
- EMAIL_PROVIDER=sendgrid -> SendGrid v3 REST API
- EMAIL_PROVIDER=resend   -> Resend REST API
- EMAIL_PROVIDER=local    -> Local JSONL outbox (demo/offline fallback)
- EMAIL_PROVIDER=auto     -> Automatically selects SendGrid / Resend / SMTP
                             when credentials are set, else local outbox.

Validates recipient email format strictly and propagates delivery failures /
bounces as EmailDeliveryError so callers & UI surface accurate status.
"""
from __future__ import annotations

import base64
import datetime
import json
import logging
import mimetypes
import os
import re
import smtplib
import uuid
from email import encoders
from email.mime.base import MIMEBase
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path
from typing import Any, Dict, List

import requests

import config.settings  # noqa: F401 - ensures .env is loaded
from src.tools.base_tool import BaseTool, ToolSchema

logger = logging.getLogger("agentic.tools.email")

DATA_DIR = Path(__file__).resolve().parents[3] / "data"
DEFAULT_OUTBOX_PATH = DATA_DIR / "outbox.jsonl"
DEFAULT_ATTACHMENTS_DIR = DATA_DIR / "email_attachments"
MAX_ATTACHMENT_BYTES = 15 * 1024 * 1024
MAX_TOTAL_ATTACHMENTS_BYTES = 20 * 1024 * 1024

EMAIL_FORMAT_REGEX = re.compile(
    r"^[a-zA-Z0-9.!#$%&'*+/=?^_`{|}~-]+@[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)+$"
)


class EmailDeliveryError(RuntimeError):
    """Raised when an email send or recipient delivery fails/bounces."""


def validate_email_address(raw_email: Any) -> str:
    """Validates and normalizes a single email address, preventing header injection."""
    if not isinstance(raw_email, str):
        raise ValueError("Please provide a valid email address.")
    cleaned = raw_email.strip()
    if not cleaned:
        raise ValueError("email tool requires a non-empty 'to' recipient address.")
    if "\r" in cleaned or "\n" in cleaned:
        raise ValueError("Email address contains invalid newline characters.")
    if len(cleaned) > 254 or not EMAIL_FORMAT_REGEX.match(cleaned):
        raise ValueError(f"Please provide a valid email address (got '{cleaned}').")
    return cleaned.lower()


def validate_recipients(raw_to: Any) -> List[str]:
    """Supports either a single email string, comma-separated emails, or a list of emails."""
    if isinstance(raw_to, (list, tuple)):
        items = list(raw_to)
    elif isinstance(raw_to, str):
        items = [part.strip() for part in raw_to.split(",") if part.strip()]
    else:
        items = []

    if not items:
        raise ValueError("email tool requires a valid email address in 'to'.")

    return [validate_email_address(item) for item in items]


_SAFE_ATTACHMENT_ID = re.compile(r"^[a-f0-9]{8,32}$")


def sanitize_attachment_filename(raw_name: str) -> str:
    base = Path(str(raw_name or "attachment.bin")).name
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", base).strip("._")
    return (cleaned or "attachment.bin")[:120]


def save_uploaded_attachment(
    filename: str,
    data: bytes,
    content_type: str | None = None,
    attachments_dir: Path | str | None = None,
) -> Dict[str, Any]:
    """Saves an uploaded file/image safely and returns its staged attachment metadata."""
    if not data:
        raise ValueError("Uploaded attachment file is empty.")
    if len(data) > MAX_ATTACHMENT_BYTES:
        raise ValueError("Attachment exceeds maximum file size of 15 MB.")

    safe_name = sanitize_attachment_filename(filename)
    guessed_type = content_type or mimetypes.guess_type(safe_name)[0] or "application/octet-stream"
    att_id = uuid.uuid4().hex[:16]
    root = Path(attachments_dir or DEFAULT_ATTACHMENTS_DIR)
    root.mkdir(parents=True, exist_ok=True)

    blob_path = root / f"{att_id}_{safe_name}"
    meta_path = root / f"{att_id}.meta.json"
    blob_path.write_bytes(data)
    meta = {
        "attachment_id": att_id,
        "filename": safe_name,
        "content_type": guessed_type,
        "size_bytes": len(data),
        "is_image": guessed_type.startswith("image/"),
        "blob_name": blob_path.name,
    }
    meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return meta


def resolve_email_attachments(
    raw_attachments: Any,
    attachments_dir: Path | str | None = None,
) -> List[Dict[str, Any]]:
    """Resolves staged attachment_ids, base64 payloads, or sandbox paths into binary parts."""
    if not raw_attachments:
        return []
    if not isinstance(raw_attachments, list):
        raise ValueError("'attachments' must be a list of attachment objects.")

    root = Path(attachments_dir or DEFAULT_ATTACHMENTS_DIR).resolve()
    data_root = DATA_DIR.resolve()
    resolved: List[Dict[str, Any]] = []
    total_bytes = 0

    for item in raw_attachments:
        if not isinstance(item, dict):
            continue
        data: bytes | None = None
        filename = ""
        content_type = ""

        att_id = str(item.get("attachment_id") or "").strip()
        if att_id:
            if not _SAFE_ATTACHMENT_ID.match(att_id):
                raise ValueError(f"Invalid attachment_id '{att_id}'.")
            meta_path = root / f"{att_id}.meta.json"
            if not meta_path.exists():
                raise ValueError(f"Staged attachment '{att_id}' was not found.")
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            blob_path = (root / meta["blob_name"]).resolve()
            if root not in blob_path.parents or not blob_path.exists():
                raise ValueError(f"Attachment payload for '{att_id}' is missing.")
            data = blob_path.read_bytes()
            filename = str(item.get("filename") or meta.get("filename") or "attachment.bin")
            content_type = str(item.get("content_type") or meta.get("content_type") or "application/octet-stream")
        elif item.get("content_base64"):
            raw_b64 = str(item.get("content_base64"))
            if "," in raw_b64 and raw_b64.startswith("data:"):
                raw_b64 = raw_b64.split(",", 1)[1]
            data = base64.b64decode(raw_b64, validate=True)
            filename = sanitize_attachment_filename(str(item.get("filename") or "attachment.bin"))
            content_type = (
                str(item.get("content_type") or "").strip()
                or mimetypes.guess_type(filename)[0]
                or "application/octet-stream"
            )
        elif item.get("path"):
            candidate = Path(str(item.get("path"))).resolve()
            if data_root not in candidate.parents or not candidate.is_file():
                raise ValueError("Attachment path must refer to an existing file inside data workspace.")
            data = candidate.read_bytes()
            filename = sanitize_attachment_filename(str(item.get("filename") or candidate.name))
            content_type = (
                str(item.get("content_type") or "").strip()
                or mimetypes.guess_type(filename)[0]
                or "application/octet-stream"
            )
        else:
            continue

        if len(data) > MAX_ATTACHMENT_BYTES:
            raise ValueError(f"Attachment '{filename}' exceeds 15 MB limit.")
        total_bytes += len(data)
        if total_bytes > MAX_TOTAL_ATTACHMENTS_BYTES:
            raise ValueError("Total email attachments exceed 20 MB limit.")

        resolved.append(
            {
                "attachment_id": att_id or None,
                "filename": sanitize_attachment_filename(filename),
                "content_type": content_type,
                "data": data,
                "size_bytes": len(data),
            }
        )

    return resolved


class MailConnector(BaseTool):
    name = "email"
    schema = ToolSchema(
        input_fields=["to", "subject", "body", "attachments"],
        output_fields=["confirmation", "message_id", "status", "provider", "to", "attachments"],
    )

    def __init__(self, outbox_path: Path | str = DEFAULT_OUTBOX_PATH):
        self.outbox_path = Path(outbox_path)
        self.outbox_path.parent.mkdir(parents=True, exist_ok=True)

    @property
    def provider(self) -> str:
        explicit = (os.environ.get("EMAIL_PROVIDER") or "").strip().lower()
        if explicit and explicit != "auto":
            return explicit
        if os.environ.get("SENDGRID_API_KEY"):
            return "sendgrid"
        if os.environ.get("RESEND_API_KEY"):
            return "resend"
        if os.environ.get("SMTP_HOST"):
            return "smtp"
        return "local"

    @property
    def smtp_host(self) -> str | None:
        val = os.environ.get("SMTP_HOST")
        return val.strip() if val and val.strip() else None

    @property
    def smtp_port(self) -> int:
        raw = os.environ.get("SMTP_PORT", "587")
        try:
            return int(raw)
        except ValueError:
            return 587

    @property
    def smtp_user(self) -> str | None:
        val = os.environ.get("SMTP_USER")
        return val.strip() if val and val.strip() else None

    @property
    def smtp_password(self) -> str | None:
        raw = os.environ.get("SMTP_PASSWORD")
        if raw and raw.strip():
            return raw.strip().replace(" ", "")
        return None

    @property
    def sender_address(self) -> str:
        sender = (
            os.environ.get("EMAIL_FROM")
            or os.environ.get("SMTP_FROM")
            or self.smtp_user
            or "noreply@agenx.local"
        ).strip()
        return sender

    def run(self, args: Dict[str, Any]) -> Dict[str, Any]:
        recipients = validate_recipients(args.get("to"))
        raw_subject = str(args.get("subject") or "(no subject)").replace("\r", " ").replace("\n", " ").strip()
        subject = raw_subject or "(no subject)"
        body = str(args.get("body") or "").strip()
        resolved_attachments = resolve_email_attachments(args.get("attachments"))
        attachment_meta = [
            {
                "attachment_id": a.get("attachment_id"),
                "filename": a["filename"],
                "content_type": a["content_type"],
                "size_bytes": a["size_bytes"],
            }
            for a in resolved_attachments
        ]

        message_id = f"<{uuid.uuid4().hex}@agenx.local>"
        provider = self.provider

        try:
            if provider == "smtp":
                if not self.smtp_host:
                    raise EmailDeliveryError("SMTP provider selected but SMTP_HOST is not configured.")
                self._send_smtp(recipients, subject, body, message_id, attachments=resolved_attachments)
                status = "sent"
                transport = f"smtp ({self.smtp_host})"
            elif provider == "resend":
                api_key = (os.environ.get("RESEND_API_KEY") or "").strip()
                if not api_key:
                    raise EmailDeliveryError("Resend provider selected but RESEND_API_KEY is not configured.")
                external_id = self._send_resend(recipients, subject, body, api_key, attachments=resolved_attachments)
                if external_id:
                    message_id = external_id
                status = "sent"
                transport = "resend"
            elif provider == "sendgrid":
                api_key = (os.environ.get("SENDGRID_API_KEY") or "").strip()
                if not api_key:
                    raise EmailDeliveryError("SendGrid provider selected but SENDGRID_API_KEY is not configured.")
                external_id = self._send_sendgrid(recipients, subject, body, api_key, attachments=resolved_attachments)
                if external_id:
                    message_id = external_id
                status = "sent"
                transport = "sendgrid"
            elif provider == "local":
                status = "queued_local"
                transport = "local_outbox"
            else:
                raise EmailDeliveryError(f"Unsupported EMAIL_PROVIDER '{provider}'.")
        except EmailDeliveryError as exc:
            self._write_local(
                recipients,
                subject,
                body,
                message_id,
                transport=provider,
                status="failed",
                error=str(exc),
                attachments=attachment_meta,
            )
            raise
        except Exception as exc:
            err_msg = f"Email delivery failed via {provider}: {exc}"
            logger.error("%s", err_msg)
            self._write_local(
                recipients,
                subject,
                body,
                message_id,
                transport=provider,
                status="failed",
                error=err_msg,
                attachments=attachment_meta,
            )
            raise EmailDeliveryError(err_msg) from exc

        self._write_local(
            recipients,
            subject,
            body,
            message_id,
            transport=transport,
            status=status,
            attachments=attachment_meta,
        )

        to_display = ", ".join(recipients)
        att_suffix = (
            f" with {len(attachment_meta)} attachment(s) ({', '.join(a['filename'] for a in attachment_meta)})"
            if attachment_meta
            else ""
        )
        confirmation = (
            f"Email successfully delivered to {to_display} via {transport}{att_suffix}."
            if status == "sent"
            else f"Email to {to_display}{att_suffix} recorded in local outbox (no live email provider configured)."
        )

        return {
            "confirmation": confirmation,
            "message_id": message_id,
            "to": recipients[0] if len(recipients) == 1 else to_display,
            "recipients": recipients,
            "subject": subject,
            "status": status,
            "provider": provider,
            "transport": transport,
            "attachments": attachment_meta,
        }

    def _write_local(
        self,
        recipients: List[str],
        subject: str,
        body: str,
        message_id: str,
        transport: str = "local_outbox",
        status: str = "queued_local",
        error: str | None = None,
        attachments: List[Dict[str, Any]] | None = None,
    ) -> None:
        record: Dict[str, Any] = {
            "message_id": message_id,
            "to": recipients[0] if len(recipients) == 1 else ", ".join(recipients),
            "recipients": recipients,
            "subject": subject,
            "body": body,
            "transport": transport,
            "status": status,
            "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        }
        if attachments:
            record["attachments"] = attachments
        if error:
            record["error"] = error
        with open(self.outbox_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(record) + "\n")

    def _send_smtp(
        self,
        recipients: List[str],
        subject: str,
        body: str,
        message_id: str,
        attachments: List[Dict[str, Any]] | None = None,
    ) -> None:
        sender = self.sender_address
        if attachments:
            msg: Any = MIMEMultipart()
            msg.attach(MIMEText(body, "plain", "utf-8"))
            for att in attachments:
                ctype = att.get("content_type") or "application/octet-stream"
                maintype, subtype = ctype.split("/", 1) if "/" in ctype else ("application", "octet-stream")
                part = MIMEBase(maintype, subtype)
                part.set_payload(att["data"])
                encoders.encode_base64(part)
                part.add_header(
                    "Content-Disposition",
                    "attachment",
                    filename=att["filename"],
                )
                msg.attach(part)
        else:
            msg = MIMEText(body, "plain", "utf-8")
        msg["Subject"] = subject
        msg["From"] = sender
        msg["To"] = ", ".join(recipients)
        msg["Message-ID"] = message_id

        host = self.smtp_host or ""
        port = self.smtp_port
        use_ssl = os.environ.get("SMTP_USE_SSL", "false").strip().lower() == "true" or port == 465
        use_tls = os.environ.get("SMTP_USE_TLS", "true").strip().lower() == "true"

        try:
            smtp_cls = smtplib.SMTP_SSL if use_ssl else smtplib.SMTP
            with smtp_cls(host, port, timeout=15) as server:
                if not use_ssl and use_tls:
                    server.starttls()
                user = self.smtp_user
                password = self.smtp_password
                if user and password:
                    server.login(user, password)
                refused = server.sendmail(sender, recipients, msg.as_string())
                if refused:
                    details = "; ".join(f"{addr}: {info}" for addr, info in refused.items())
                    raise EmailDeliveryError(f"Email delivery bounced/refused for {details}")
        except EmailDeliveryError:
            raise
        except smtplib.SMTPRecipientsRefused as exc:
            details = "; ".join(f"{addr}: {info}" for addr, info in exc.recipients.items())
            raise EmailDeliveryError(f"Email delivery failed (recipient bounced/refused): {details}") from exc
        except smtplib.SMTPAuthenticationError as exc:
            raise EmailDeliveryError(f"Email delivery failed (SMTP authentication error): {exc}") from exc
        except Exception as exc:
            raise EmailDeliveryError(f"Email delivery failed via SMTP: {exc}") from exc

    def _send_resend(
        self,
        recipients: List[str],
        subject: str,
        body: str,
        api_key: str,
        attachments: List[Dict[str, Any]] | None = None,
    ) -> str:
        payload: Dict[str, Any] = {
            "from": self.sender_address,
            "to": recipients,
            "subject": subject,
            "text": body,
        }
        if attachments:
            payload["attachments"] = [
                {
                    "filename": a["filename"],
                    "content": base64.b64encode(a["data"]).decode("ascii"),
                }
                for a in attachments
            ]
        resp = requests.post(
            "https://api.resend.com/emails",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json=payload,
            timeout=15.0,
        )
        if resp.status_code >= 400:
            raise EmailDeliveryError(f"Email delivery failed via Resend ({resp.status_code}): {resp.text[:300]}")
        try:
            return str(resp.json().get("id") or "")
        except Exception:
            return ""

    def _send_sendgrid(
        self,
        recipients: List[str],
        subject: str,
        body: str,
        api_key: str,
        attachments: List[Dict[str, Any]] | None = None,
    ) -> str:
        payload: Dict[str, Any] = {
            "personalizations": [{"to": [{"email": addr} for addr in recipients]}],
            "from": {"email": self.sender_address},
            "subject": subject,
            "content": [{"type": "text/plain", "value": body}],
        }
        if attachments:
            payload["attachments"] = [
                {
                    "content": base64.b64encode(a["data"]).decode("ascii"),
                    "type": a.get("content_type") or "application/octet-stream",
                    "filename": a["filename"],
                    "disposition": "attachment",
                }
                for a in attachments
            ]
        resp = requests.post(
            "https://api.sendgrid.com/v3/mail/send",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json=payload,
            timeout=15.0,
        )
        if resp.status_code >= 400:
            raise EmailDeliveryError(
                f"Email delivery failed via SendGrid ({resp.status_code}): {resp.text[:300]}"
            )
        return str(resp.headers.get("X-Message-Id") or "")

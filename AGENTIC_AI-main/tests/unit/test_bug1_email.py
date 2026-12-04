"""Reproduction & verification tests for Bug 1: Per-user email sending & delivery status."""
from unittest.mock import Mock, patch

import pytest
from fastapi.testclient import TestClient

from src.agents.planner import PlannerAgent, parse_email_intent
from src.api.auth import UserSessionManager
from src.api.main import app
from src.tools.connectors.mail_connector import MailConnector


class TestBug1NoHardcodedOwnerEmail:
    def test_parse_email_intent_does_not_fall_back_to_hardcoded_owner(self, monkeypatch):
        monkeypatch.delenv("SMTP_USER", raising=False)
        monkeypatch.delenv("SMTP_FROM", raising=False)
        to_addr, subject, body = parse_email_intent("Send me an email summary of today's tasks")
        assert to_addr == ""
        assert "vasusinghal" not in to_addr.lower()

    def test_parse_email_intent_uses_per_user_recipient_when_prompt_omits_email(self, monkeypatch):
        monkeypatch.setenv("SMTP_USER", "owner@example.org")
        to_addr, _, _ = parse_email_intent(
            "Send an email with my daily summary",
            default_recipient="other.user@example.net",
        )
        assert to_addr == "other.user@example.net"

    def test_parse_email_intent_strips_trailing_punctuation(self):
        to_addr, _, _ = parse_email_intent("Please email the build report to alice.smith@company.org.")
        assert to_addr == "alice.smith@company.org"

    def test_auth_me_does_not_return_hardcoded_owner_when_unauthenticated(self, tmp_path, monkeypatch):
        from src.api import routes

        monkeypatch.setattr(routes, "user_manager", UserSessionManager(store_path=tmp_path / "users.json"))
        client = TestClient(app)
        resp = client.get("/api/auth/me")
        if resp.status_code == 200:
            email = (resp.json().get("user") or {}).get("email", "")
            assert "vasusinghal" not in email.lower()
        else:
            assert resp.status_code == 401

    def test_different_users_authenticate_with_their_own_email(self, tmp_path, monkeypatch):
        from src.api import routes

        monkeypatch.setattr(routes, "user_manager", UserSessionManager(store_path=tmp_path / "users.json"))
        client = TestClient(app)
        signup = client.post(
            "/api/auth/signup",
            json={"name": "Alice Tester", "email": "alice.tester@example.com", "password": "Password1!"},
        )
        assert signup.status_code == 200
        me = client.get("/api/auth/me")
        assert me.status_code == 200
        assert me.json()["user"]["email"] == "alice.tester@example.com"

        # When Alice triggers a run omitting an email in the prompt, it uses Alice's session email
        run_resp = client.post("/api/runs", json={"goal": "Send me an email summary"})
        assert run_resp.status_code == 200
        data = run_resp.json()
        assert data["verification"]["passed"] is True
        assert data["email_delivery"]["to"] == "alice.tester@example.com"


class TestBug1ValidationAndFailureHandling:
    def test_invalid_email_format_raises_value_error(self, tmp_path):
        mailer = MailConnector(outbox_path=tmp_path / "outbox.jsonl")
        with pytest.raises(ValueError, match="valid email"):
            mailer.run({"to": "not-an-email", "subject": "Test", "body": "Hello"})

    def test_smtp_send_failure_is_not_swallowed(self, tmp_path, monkeypatch):
        monkeypatch.setenv("EMAIL_PROVIDER", "smtp")
        monkeypatch.setenv("SMTP_HOST", "smtp.example.test")
        monkeypatch.setenv("SMTP_USER", "sender@example.test")
        monkeypatch.setenv("SMTP_PASSWORD", "app-pass")
        mailer = MailConnector(outbox_path=tmp_path / "outbox.jsonl")

        with patch("smtplib.SMTP", side_effect=OSError("Connection refused")):
            with pytest.raises(RuntimeError, match="Email delivery failed"):
                mailer.run({"to": "user@example.com", "subject": "Hello", "body": "World"})

    def test_smtp_bounce_refused_recipient_raises(self, tmp_path, monkeypatch):
        monkeypatch.setenv("EMAIL_PROVIDER", "smtp")
        monkeypatch.setenv("SMTP_HOST", "smtp.example.test")
        monkeypatch.setenv("SMTP_USER", "sender@example.test")
        monkeypatch.setenv("SMTP_PASSWORD", "app-pass")
        mailer = MailConnector(outbox_path=tmp_path / "outbox.jsonl")

        mock_smtp = Mock()
        mock_smtp.__enter__ = Mock(return_value=mock_smtp)
        mock_smtp.__exit__ = Mock(return_value=False)
        mock_smtp.sendmail.return_value = {"bounced@example.com": (550, b"5.1.1 User unknown")}

        with patch("smtplib.SMTP", return_value=mock_smtp):
            with pytest.raises(RuntimeError, match="bounced@example.com"):
                mailer.run({"to": "bounced@example.com", "subject": "Hello", "body": "World"})

    def test_smtp_use_tls_false_env_override_respected(self, tmp_path, monkeypatch):
        monkeypatch.setenv("EMAIL_PROVIDER", "smtp")
        monkeypatch.setenv("SMTP_HOST", "smtp.example.test")
        monkeypatch.setenv("SMTP_USE_TLS", "false")
        mailer = MailConnector(outbox_path=tmp_path / "outbox.jsonl")

        mock_smtp = Mock()
        mock_smtp.__enter__ = Mock(return_value=mock_smtp)
        mock_smtp.__exit__ = Mock(return_value=False)
        mock_smtp.sendmail.return_value = {}

        with patch("smtplib.SMTP", return_value=mock_smtp):
            mailer.run({"to": "user@example.com", "subject": "No TLS", "body": "Test"})
        mock_smtp.starttls.assert_not_called()

    def test_resend_provider_sends_via_api(self, tmp_path, monkeypatch):
        monkeypatch.setenv("EMAIL_PROVIDER", "resend")
        monkeypatch.setenv("RESEND_API_KEY", "re_test_placeholder_key")
        monkeypatch.setenv("EMAIL_FROM", "noreply@example.com")
        mailer = MailConnector(outbox_path=tmp_path / "outbox.jsonl")

        mock_resp = Mock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"id": "email_123"}
        with patch("requests.post", return_value=mock_resp) as mock_post:
            result = mailer.run({"to": "bob@example.com", "subject": "Hi Bob", "body": "Body"})

        assert result["status"] == "sent"
        assert result["provider"] == "resend"
        assert mock_post.call_args.args[0] == "https://api.resend.com/emails"

    def test_sendgrid_provider_sends_via_api(self, tmp_path, monkeypatch):
        monkeypatch.setenv("EMAIL_PROVIDER", "sendgrid")
        monkeypatch.setenv("SENDGRID_API_KEY", "SG.placeholder_key")
        monkeypatch.setenv("EMAIL_FROM", "noreply@example.com")
        mailer = MailConnector(outbox_path=tmp_path / "outbox.jsonl")

        mock_resp = Mock()
        mock_resp.status_code = 202
        mock_resp.headers = {"X-Message-Id": "sg_msg_123"}
        with patch("requests.post", return_value=mock_resp) as mock_post:
            result = mailer.run({"to": "carol@example.com", "subject": "Hi Carol", "body": "Body"})

        assert result["status"] == "sent"
        assert result["provider"] == "sendgrid"
        assert mock_post.call_args.args[0] == "https://api.sendgrid.com/v3/mail/send"

    def test_api_run_uses_explicit_recipient_email_for_any_user(self, monkeypatch):
        monkeypatch.setenv("EMAIL_PROVIDER", "local")
        client = TestClient(app)
        resp = client.post(
            "/api/runs",
            json={
                "goal": "Send me a weekly status update email",
                "recipient_email": "new.user@example.org",
            },
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["verification"]["passed"] is True
        email_tasks = [t for t in data["graph"]["tasks"] if t["tool_name"] == "email"]
        assert len(email_tasks) == 1
        assert email_tasks[0]["result"]["to"] == "new.user@example.org"
        assert data["email_delivery"]["to"] == "new.user@example.org"

    def test_api_run_rejects_invalid_explicit_recipient_email(self):
        client = TestClient(app)
        resp = client.post(
            "/api/runs",
            json={
                "goal": "Send me a weekly status update email",
                "recipient_email": "bad-email",
            },
        )
        assert resp.status_code == 400

    def test_api_direct_email_endpoint_handles_failures(self, monkeypatch):
        monkeypatch.setenv("EMAIL_PROVIDER", "smtp")
        monkeypatch.setenv("SMTP_HOST", "smtp.example.test")
        client = TestClient(app)
        with patch("smtplib.SMTP", side_effect=OSError("SMTP unreachable")):
            resp = client.post(
                "/api/email/send",
                json={"to": "someone@example.com", "subject": "Hi", "body": "Test"},
            )
        assert resp.status_code == 502
        assert "Email delivery failed" in resp.json()["detail"]

"""Unit tests for automatic email sending from natural-language prompts."""
import json
from unittest.mock import Mock, patch

from src.agents.autonomous import AutonomousAgentEngine
from src.agents.planner import PlannerAgent, compose_email_with_llm, parse_email_intent
from src.llm.gateway import ModelGateway
from src.llm.providers import LLMSettingsStore
from src.orchestrator.engine import WorkflowEngine
from src.tools.connectors.mail_connector import MailConnector


class TestEmailPromptFlow:
    def test_parse_email_intent_explicit_subject_and_body(self):
        prompt = "Send an email to user@test.com with subject Server Online and body All systems operational."
        to_addr, subject, body = parse_email_intent(prompt)
        assert to_addr == "user@test.com"
        assert subject == "Server Online"
        assert body == "All systems operational."

    def test_parse_email_intent_colon_style(self):
        prompt = "Send email to admin@corp.org: Subject: Urgent Notice. Body: Please check firewall logs."
        to_addr, subject, body = parse_email_intent(prompt)
        assert to_addr == "admin@corp.org"
        assert "Urgent Notice" in subject
        assert "check firewall logs" in body

    def test_pure_email_prompt_generates_minimal_clean_plan(self):
        planner = PlannerAgent()
        graph = planner.decompose("Send an email to dev@startup.com with subject New Release and body v2.0 is live.")
        task_names = [t.name for t in graph.topological_order()]
        assert "send_email_notification" in task_names
        assert "compose_email" in task_names

        email_task = next(t for t in graph.tasks.values() if t.tool_name == "email")
        assert email_task.tool_args["to"] == "dev@startup.com"
        assert email_task.tool_args["subject"] == "New Release"
        assert "v2.0 is live" in email_task.tool_args["body"]

    def test_end_to_end_email_workflow_execution(self, tmp_path):
        outbox = tmp_path / "outbox.jsonl"
        mail_tool = MailConnector(outbox_path=outbox)
        engine = WorkflowEngine()
        engine.executor.register_tool("email", mail_tool.run)

        # Mock SMTP to avoid actual network delivery during unit test
        with patch.object(mail_tool, "_send_smtp") as mock_smtp:
            state = engine.run("Send an email to client@domain.com with subject Monthly Summary and body Here is your report.")
            assert state.verification.passed is True

            email_task = next(t for t in state.graph.tasks.values() if t.tool_name == "email")
            assert email_task.status.value == "succeeded"
            assert "confirmation" in email_task.result
            assert outbox.exists()

    def test_good_morning_prompt_composes_real_greeting_not_raw_command(self):
        to_addr, subject, body = parse_email_intent("write good morning message to friend@example.com")
        assert to_addr == "friend@example.com"
        assert "good morning" in subject.lower()
        assert "workflow goal:" not in body.lower()
        assert "friend@example.com" not in body
        assert "bright" in body.lower() or "wonderful" in body.lower()

    def test_compose_email_with_hermes_llm_generates_custom_content(self, tmp_path, monkeypatch):
        monkeypatch.setenv("LLM_PROVIDER", "hermes")
        monkeypatch.setenv("HERMES_MODEL", "hermes3:8b")
        settings = LLMSettingsStore(store_path=tmp_path / "llm.json")
        gw = ModelGateway(role="planner", settings_store=settings)

        mock_resp = Mock()
        mock_resp.raise_for_status = Mock()
        mock_resp.json.return_value = {
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {
                                "subject": "Good Morning & Happy Friday!",
                                "body": "Good morning!\n\nWishing you a joyful, calm, and energizing start to your Friday.\n\nWarmly,\nAlex",
                            }
                        )
                    }
                }
            ]
        }
        with patch("src.llm.providers.requests.post", return_value=mock_resp):
            to_addr, subj, body = compose_email_with_llm(
                "write good morning message for Friday to friend@example.com",
                gateway=gw,
            )
        assert to_addr == "friend@example.com"
        assert subj == "Good Morning & Happy Friday!"
        assert "energizing start to your Friday" in body

    def test_autonomous_agent_sends_composed_good_morning_email(self, tmp_path):
        settings = LLMSettingsStore(store_path=tmp_path / "llm.json")
        auto = AutonomousAgentEngine(
            store_path=tmp_path / "sessions.json",
            sandbox_root=tmp_path / "sandboxes",
            gateway=ModelGateway(role="planner", backend_priority=["ollama"], settings_store=settings),
        )
        outbox = tmp_path / "outbox.jsonl"
        auto.registry._tools["email"] = MailConnector(outbox_path=outbox)
        with patch("requests.post", side_effect=ConnectionError("offline")):
            sess = auto.run_message(
                None,
                "write good morning message to friend@example.com",
                auto_approve_categories={"send_email"},
                background=False,
            )
        assert sess.status == "completed"
        sent_record = json.loads(outbox.read_text(encoding="utf-8").strip().splitlines()[-1])
        assert sent_record["to"] == "friend@example.com"
        assert "workflow goal:" not in sent_record["body"].lower()
        assert "good morning" in sent_record["subject"].lower()

    def test_good_morning_email_has_full_format_salutation_paragraphs_and_signoff(self):
        to_addr, subject, body = parse_email_intent(
            "write good morning message to ananya.sharma@example.com",
            sender_name="Priya Verma",
        )
        assert to_addr == "ananya.sharma@example.com"
        assert subject == "Good Morning — Wishing You a Wonderful Day Ahead!"
        paragraphs = [p.strip() for p in body.split("\n\n") if p.strip()]
        assert len(paragraphs) >= 3
        assert paragraphs[0].startswith("Hi ") or paragraphs[0].startswith("Dear ")
        assert "Ananya" in paragraphs[0]
        assert "Priya Verma" in paragraphs[-1]

    def test_resume_review_prompt_produces_full_multi_paragraph_email(self):
        to_addr, subject, body = parse_email_intent(
            "review the resume",
            default_recipient="vasusinghal2906@gmail.com",
            sender_name="Vasu Singhal",
        )
        assert to_addr == "vasusinghal2906@gmail.com"
        assert "resume review" in subject.lower()
        assert "quick note regarding review the resume" not in body.lower()
        paragraphs = [p.strip() for p in body.split("\n\n") if p.strip()]
        assert len(paragraphs) >= 4
        assert paragraphs[0] == "Dear Vasu,"
        assert "Vasu Singhal" in paragraphs[-1]

    def test_paused_email_run_persists_across_state_store_reload(self, tmp_path):
        from src.orchestrator.state import RunStateStore

        runs_file = tmp_path / "workflow_runs.json"
        outbox = tmp_path / "outbox.jsonl"
        engine1 = WorkflowEngine(state_store=RunStateStore(store_path=runs_file))
        engine1.executor.register_tool("email", MailConnector(outbox_path=outbox).run)

        paused = engine1.run(
            "review the resume",
            context={"recipient_email": "vasusinghal2906@gmail.com", "user_name": "Vasu Singhal"},
            pause_on_email=True,
        )
        assert paused.awaiting_approval is True
        assert runs_file.exists()

        # Simulate backend reload / restart creating a fresh WorkflowEngine & RunStateStore
        engine2 = WorkflowEngine(state_store=RunStateStore(store_path=runs_file))
        engine2.executor.register_tool("email", MailConnector(outbox_path=outbox).run)
        resumed = engine2.approve_email_and_resume(paused.run_id, approved=True)
        assert resumed.awaiting_approval is False
        assert resumed.verification.passed is True
        assert outbox.exists()

    def test_workflow_pauses_before_sending_email_and_sends_after_edited_approval(self, tmp_path):
        outbox = tmp_path / "outbox.jsonl"
        mail_tool = MailConnector(outbox_path=outbox)
        engine = WorkflowEngine()
        engine.executor.register_tool("email", mail_tool.run)

        state = engine.run(
            "write good morning message to friend@example.com",
            context={"user_name": "Alex"},
            pause_on_email=True,
        )
        assert state.awaiting_approval is True
        assert state.pending_approval is not None
        assert state.pending_approval["to"] == "friend@example.com"
        assert "Good Morning" in state.pending_approval["subject"]
        assert "Alex" in state.pending_approval["body"]
        assert not outbox.exists()

        edited_body = "Dear Friend,\n\nEdited warm good morning wishes!\n\nWarm regards,\nAlex"
        resumed = engine.approve_email_and_resume(
            state.run_id,
            approved=True,
            to="friend@example.com",
            subject="Warm Good Morning Wishes",
            body=edited_body,
        )
        assert resumed.awaiting_approval is False
        assert resumed.pending_approval is None
        assert resumed.verification.passed is True
        sent_record = json.loads(outbox.read_text(encoding="utf-8").strip().splitlines()[-1])
        assert sent_record["subject"] == "Warm Good Morning Wishes"
        assert sent_record["body"] == edited_body

    def test_workflow_email_approval_rejection_cancels_without_sending(self, tmp_path):
        outbox = tmp_path / "outbox.jsonl"
        mail_tool = MailConnector(outbox_path=outbox)
        engine = WorkflowEngine()
        engine.executor.register_tool("email", mail_tool.run)

        state = engine.run(
            "write good morning message to friend@example.com",
            pause_on_email=True,
        )
        assert state.awaiting_approval is True
        rejected = engine.approve_email_and_resume(state.run_id, approved=False)
        assert rejected.awaiting_approval is False
        assert rejected.verification.passed is False
        assert not outbox.exists()

    def test_autonomous_agent_pauses_for_email_approval_and_applies_edited_draft(self, tmp_path):
        settings = LLMSettingsStore(store_path=tmp_path / "llm.json")
        auto = AutonomousAgentEngine(
            store_path=tmp_path / "sessions.json",
            sandbox_root=tmp_path / "sandboxes",
            gateway=ModelGateway(role="planner", backend_priority=["ollama"], settings_store=settings),
        )
        outbox = tmp_path / "outbox.jsonl"
        auto.registry._tools["email"] = MailConnector(outbox_path=outbox)

        with patch("requests.post", side_effect=ConnectionError("offline")):
            sess = auto.run_message(
                None,
                "write good morning message to friend@example.com",
                user_name="Alex",
                background=False,
            )
        assert sess.status == "awaiting_approval"
        assert sess.pending_approval is not None
        assert sess.pending_approval["category"] == "send_email"
        assert sess.pending_approval["args"]["to"] == "friend@example.com"
        assert not outbox.exists()

        updated_body = "Hi Friend,\n\nHope your morning is bright and peaceful.\n\nWarm regards,\nAlex"
        approved_sess = auto.approve_pending_action(
            sess.session_id,
            approved=True,
            updated_args={
                "to": "friend@example.com",
                "subject": "Reviewed Good Morning Note",
                "body": updated_body,
            },
        )
        assert approved_sess.status == "completed"
        assert approved_sess.pending_approval is None
        sent_record = json.loads(outbox.read_text(encoding="utf-8").strip().splitlines()[-1])
        assert sent_record["subject"] == "Reviewed Good Morning Note"
        assert sent_record["body"] == updated_body

    def test_api_runs_require_email_approval_and_approve_endpoint(self, tmp_path):
        from fastapi.testclient import TestClient
        from src.api.main import app
        from src.api import routes as api_routes

        outbox = tmp_path / "outbox.jsonl"
        mail_tool = MailConnector(outbox_path=outbox)
        orig_email_tool = api_routes.engine.executor.tools.get("email")
        api_routes.engine.executor.register_tool("email", mail_tool.run)
        try:
            client = TestClient(app)
            create_resp = client.post(
                "/api/runs",
                json={
                    "goal": "write good morning message",
                    "recipient_email": "friend@example.com",
                    "require_email_approval": True,
                },
            )
            assert create_resp.status_code == 200
            run_data = create_resp.json()
            assert run_data["awaiting_approval"] is True
            assert run_data["pending_approval"]["to"] == "friend@example.com"
            assert run_data["email_delivery"]["status"] == "awaiting_approval"
            assert not outbox.exists()

            approve_resp = client.post(
                f"/api/runs/{run_data['run_id']}/approve_email",
                json={
                    "approved": True,
                    "to": "friend@example.com",
                    "subject": "API Reviewed Morning Greeting",
                    "body": "Good morning,\n\nApproved right before sending.\n\nWarm regards,\nTester",
                },
            )
            assert approve_resp.status_code == 200
            approved_data = approve_resp.json()
            assert approved_data["awaiting_approval"] is False
            assert approved_data["verification"]["passed"] is True
            sent_record = json.loads(outbox.read_text(encoding="utf-8").strip().splitlines()[-1])
            assert sent_record["subject"] == "API Reviewed Morning Greeting"
        finally:
            if orig_email_tool is not None:
                api_routes.engine.executor.register_tool("email", orig_email_tool)

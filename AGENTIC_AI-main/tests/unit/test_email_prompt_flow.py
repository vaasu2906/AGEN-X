"""Unit tests for automatic email sending from natural-language prompts."""
from unittest.mock import Mock, patch

from src.agents.planner import PlannerAgent, parse_email_intent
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

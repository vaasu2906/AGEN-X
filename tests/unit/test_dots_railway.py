"""Unit tests for the DOTS Railway Booking Agent (Planner, Scheduler, Executor, Critic Governance & API)."""
from __future__ import annotations

import datetime
import json
import time
from unittest.mock import Mock, patch

import pytest
from fastapi.testclient import TestClient

from src.agents.autonomous import AutonomousAgentEngine
from src.agents.specialized.dots_railway import IST, DotsRailwayManager
from src.api.main import app
from src.llm.gateway import ModelGateway
from src.llm.providers import LLMSettingsStore
from src.observability.audit_logger import AuditLogger
from src.tools.connectors.railway_connector import RailwayConnector


def _make_manager(tmp_path) -> DotsRailwayManager:
    mgr = DotsRailwayManager(
        store_path=tmp_path / "rail_bookings.json",
        vault_path=tmp_path / "rail_vault.json",
        auditor=AuditLogger(log_path=tmp_path / "audit.jsonl"),
    )
    mgr.vault.update(
        {
            "wallet_balance": 5000.0,
            "passengers": [
                {
                    "name": "Aarav Sharma",
                    "age": 29,
                    "gender": "M",
                    "berth_preference": "SL",
                    "id_type": "AADHAAR",
                    "id_last4": "4321",
                }
            ],
        }
    )
    return mgr


class TestDotsRailwayPlannerAndScheduler:
    def test_parses_saharanpur_to_ghaziabad_10am_infers_ac_and_schedules_window(self, tmp_path):
        mgr = _make_manager(tmp_path)
        fixed_now = datetime.datetime(2026, 12, 4, 12, 0, tzinfo=IST)
        job = mgr.plan_and_create(
            "Book my ticket tomorrow Tatkal sharp 10 AM from Saharanpur to Ghaziabad",
            now_ist=fixed_now,
        )

        assert job.origin_code == "SRE"
        assert job.destination_code == "GZB"
        assert job.journey_date == "2026-12-05"
        assert job.travel_class == "3A"
        assert job.quota == "TATKAL"
        assert job.status == "SCHEDULED"
        assert job.window_info["execution_label"] == "09:59:45 AM IST"
        assert job.window_info["submit_label"] == "10:00:00 AM IST"

        summary = job.format_confirmation_summary()
        assert "Saharanpur (SRE) → Ghaziabad (GZB)" in summary
        assert "2026-12-05 | Execution at 09:59:45 AM IST" in summary
        assert "3A | TATKAL" in summary
        assert "Aarav Sharma, 29, M" in summary
        assert "`SCHEDULED — Ready for Tatkal Window`" in summary

    def test_11am_infers_sleeper_1059_window_and_missing_fields_prompt_before_locking(self, tmp_path):
        mgr = DotsRailwayManager(
            store_path=tmp_path / "rail_bookings.json",
            vault_path=tmp_path / "empty_vault.json",
            auditor=AuditLogger(log_path=tmp_path / "audit.jsonl"),
        )
        fixed_now = datetime.datetime(2026, 12, 4, 12, 0, tzinfo=IST)

        # Vault empty + no passengers -> must stay AWAITING_DETAILS and NOT schedule
        pending = mgr.plan_and_create(
            "Book my ticket tomorrow Tatkal sharp 11 AM from New Delhi to Lucknow",
            now_ist=fixed_now,
        )
        assert pending.origin_code == "NDLS"
        assert pending.destination_code == "LKO"
        assert pending.travel_class == "SL"
        assert pending.status == "AWAITING_DETAILS"
        assert "passenger_profile" in pending.missing_fields

        # Completing details locks the Non-AC 10:59:45 AM IST Tatkal window
        completed = mgr.complete_details(
            pending.booking_id,
            {"passengers": [{"name": "Riya Verma", "age": 26, "gender": "F", "berth_preference": "LB"}]},
        )
        assert completed.status == "SCHEDULED"
        assert completed.window_info["execution_label"] == "10:59:45 AM IST"
        assert completed.window_info["submit_label"] == "11:00:00 AM IST"


class TestDotsRailwayExecutorCaptchaFallbackAndCritic:
    def test_fallback_routing_switches_on_regret_or_high_waitlist(self, tmp_path):
        mgr = _make_manager(tmp_path)
        job = mgr.plan_and_create("Book tomorrow Tatkal sharp 10 AM from Saharanpur to Ghaziabad")
        # Force primary train to REGRET and secondary train to TQWL > 10 so third train is chosen
        job.candidate_trains[0]["availability"] = {"status": "REGRET", "seats": 0, "waitlist": 0}
        job.candidate_trains[1]["availability"] = {"status": "TQWL", "seats": 0, "waitlist": 15}
        job.candidate_trains[2]["availability"] = {"status": "CNF", "seats": 9, "waitlist": 0}

        mgr.pre_warm(job.booking_id)
        after_exec = mgr.execute_booking_window(job.booking_id)

        assert after_exec.status == "CAPTCHA_HANDOFF"
        assert after_exec.selected_train["train_no"] == job.candidate_trains[2]["train_no"]
        assert any("Fallback routing active" in n for n in after_exec.notes)

    def test_human_captcha_handoff_and_mode_a_upi_90s_window(self, tmp_path):
        mgr = _make_manager(tmp_path)
        job = mgr.plan_and_create(
            "Book tomorrow Tatkal sharp 10 AM from Saharanpur to Ghaziabad",
            payment_mode="UPI_APPROVAL",
            auto_debit=False,
        )
        mgr.pre_warm(job.booking_id)
        step_cap = mgr.execute_booking_window(job.booking_id)
        # Strictly pauses at human CAPTCHA handoff (never auto-solved)
        assert step_cap.status == "CAPTCHA_HANDOFF"

        step_pay = mgr.complete_captcha_handoff(job.booking_id)
        assert step_pay.status == "PAYMENT_PENDING"
        assert step_pay.payment_request["mode"] == "UPI_APPROVAL"
        assert step_pay.payment_request["timeout_seconds"] == 90

        # Expired > 90s must fail cleanly
        expired = mgr.authorize_payment(
            job.booking_id, approved=True, now_ts=step_pay.payment_request["expires_at_ts"] + 5.0
        )
        assert expired.status == "FAILED"
        assert "90-second" in (expired.error or "")

        # Now verify timely approval confirms ticket and verifies SHA-256 audit chain
        job2 = mgr.plan_and_create("Book tomorrow Tatkal sharp 10 AM from Saharanpur to Ghaziabad")
        mgr.execute_booking_window(job2.booking_id)
        mgr.complete_captcha_handoff(job2.booking_id)
        confirmed = mgr.authorize_payment(job2.booking_id, approved=True)
        assert confirmed.status == "CONFIRMED"
        assert confirmed.pnr and len(confirmed.pnr) == 10
        assert mgr.auditor.verify_integrity() is True

    def test_mode_b_wallet_auto_debit_and_critic_surge_fallback(self, tmp_path):
        mgr = _make_manager(tmp_path)
        # Case 1: Fare within cap -> Critic authorizes wallet auto-debit directly
        job_ok = mgr.plan_and_create(
            "Book tomorrow Tatkal 3A from Saharanpur to Ghaziabad",
            payment_mode="WALLET_AUTO_DEBIT",
            auto_debit=True,
            max_budget_limit=1500.0,
            require_captcha_handoff=False,
        )
        res_ok = mgr.execute_booking_window(job_ok.booking_id, surge_multiplier=1.0)
        assert res_ok.status == "CONFIRMED"
        assert res_ok.payment_request["mode"] == "WALLET_AUTO_DEBIT"
        assert mgr.vault.get()["wallet_balance"] < 5000.0

        # Case 2: Surge pushes fare above max_budget_limit -> Critic aborts auto-debit and falls back to Mode A
        job_surge = mgr.plan_and_create(
            "Book tomorrow Tatkal 3A from Saharanpur to Ghaziabad",
            payment_mode="WALLET_AUTO_DEBIT",
            auto_debit=True,
            max_budget_limit=1000.0,
            require_captcha_handoff=False,
        )
        res_surge = mgr.execute_booking_window(job_surge.booking_id, surge_multiplier=2.5)
        assert res_surge.status == "PAYMENT_PENDING"
        assert res_surge.payment_request["mode"] == "UPI_APPROVAL"
        assert any("Critic aborted Wallet Auto-Debit" in n for n in res_surge.notes)


class TestDotsRailwayAPIAndAgent:
    def test_railway_api_lifecycle_and_autonomous_agent_intent(self, tmp_path, monkeypatch):
        from src.api import routes

        mgr = _make_manager(tmp_path)
        monkeypatch.setattr(routes, "dots_railway_manager", mgr)
        client = TestClient(app)

        st_res = client.get("/api/railway/stations?q=saharanpur")
        assert st_res.status_code == 200
        assert st_res.json()["stations"][0]["code"] == "SRE"

        create_res = client.post(
            "/api/railway/bookings",
            json={"command": "Book my ticket tomorrow Tatkal sharp 10 AM from Saharanpur to Ghaziabad"},
        )
        assert create_res.status_code == 200
        bid = create_res.json()["booking"]["booking_id"]
        assert create_res.json()["booking"]["status"] == "SCHEDULED"

        assert client.post(f"/api/railway/bookings/{bid}/pre-warm").json()["booking"]["status"] == "PRE_WARMED"
        assert client.post(f"/api/railway/bookings/{bid}/execute", json={}).json()["booking"]["status"] == "CAPTCHA_HANDOFF"
        assert client.post(f"/api/railway/bookings/{bid}/captcha").json()["booking"]["status"] == "PAYMENT_PENDING"

        pay_res = client.post(f"/api/railway/bookings/{bid}/payment", json={"approved": True})
        assert pay_res.status_code == 200
        assert pay_res.json()["booking"]["status"] == "CONFIRMED"

        # Verify AutonomousAgentEngine handles natural language Tatkal booking seamlessly
        settings = LLMSettingsStore(store_path=tmp_path / "llm.json")
        auto = AutonomousAgentEngine(
            store_path=tmp_path / "sessions.json",
            sandbox_root=tmp_path / "sandboxes",
            gateway=ModelGateway(role="planner", backend_priority=["ollama"], settings_store=settings),
        )
        auto.registry._tools["railway"] = RailwayConnector(manager=mgr)
        with patch("requests.post", side_effect=ConnectionError("offline")):
            sess = auto.run_message(
                None,
                "Book my ticket tomorrow Tatkal sharp 10 AM from Saharanpur to Ghaziabad",
                background=False,
            )
        assert sess.status == "completed"
        assert any(tc["tool"] == "railway" for tc in sess.tool_calls)
        assert "SRE" in sess.messages[-1]["content"]
        assert "GZB" in sess.messages[-1]["content"]

    def test_assisted_live_irctc_handoff_and_real_pnr_recording(self, tmp_path, monkeypatch):
        from src.api import routes

        mgr = _make_manager(tmp_path)
        monkeypatch.setattr(routes, "dots_railway_manager", mgr)
        client = TestClient(app)

        create_res = client.post(
            "/api/railway/bookings",
            json={
                "command": "Book tomorrow Tatkal sharp 10 AM from Saharanpur to Ghaziabad",
                "execution_mode": "assisted_live",
            },
        )
        assert create_res.status_code == 200
        booking = create_res.json()["booking"]
        bid = booking["booking_id"]
        assert booking["assisted_handoff"]["irctc_portal_url"] == "https://www.irctc.co.in/nget/train-search"
        assert "SRE" in booking["assisted_handoff"]["copy_block"]

        handoff_res = client.post(f"/api/railway/bookings/{bid}/live-handoff")
        assert handoff_res.status_code == 200
        assert handoff_res.json()["booking"]["status"] == "LIVE_CHECKOUT_HANDOFF"

        # Invalid PNR format rejected cleanly
        bad_pnr = client.post(f"/api/railway/bookings/{bid}/confirm-real-pnr", json={"pnr": "123"})
        assert bad_pnr.status_code == 400

        # Valid 10-digit real IRCTC PNR recorded cleanly
        ok_pnr = client.post(
            f"/api/railway/bookings/{bid}/confirm-real-pnr",
            json={"pnr": "4128901234", "train_no": "12056", "exact_fare": 890.0, "berth_status": "CNF/B2/18"},
        )
        assert ok_pnr.status_code == 200
        final_b = ok_pnr.json()["booking"]
        assert final_b["status"] == "CONFIRMED"
        assert final_b["pnr"] == "4128901234"
        assert final_b["ticket_summary"]["source"] == "official_irctc_live"

    def test_dots_railway_and_swe_coder_route_exclusively_to_local_hermes_without_api_key(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setenv("LLM_PROVIDER", "hermes")
        monkeypatch.setenv("HERMES_MODEL", "hermes3:8b")
        monkeypatch.setenv("AGENTIC_ALLOW_CLOUD_FALLBACK", "0")
        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)

        settings = LLMSettingsStore(store_path=tmp_path / "llm.json")
        gw_planner = ModelGateway(role="planner", settings_store=settings)
        mgr = DotsRailwayManager(
            store_path=tmp_path / "rail_bookings.json",
            vault_path=tmp_path / "rail_vault.json",
            auditor=AuditLogger(log_path=tmp_path / "audit.jsonl"),
            gateway=gw_planner,
        )
        mgr.vault.update(
            {
                "passengers": [
                    {"name": "Vasu", "age": 24, "gender": "M", "berth_preference": "SL"}
                ]
            }
        )

        fixed_now = datetime.datetime(2026, 12, 4, 12, 0, tzinfo=IST)

        def fake_post(url, *args, **kwargs):
            resp = Mock()
            resp.raise_for_status = Mock()
            model = kwargs["json"]["model"]
            assert model == "hermes3:8b"
            assert "11434" in url
            resp.json.return_value = {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "origin": "New Delhi",
                                    "destination": "Patna",
                                    "journey_date": "2026-12-05",
                                    "travel_class": "2A",
                                    "quota": "TATKAL",
                                    "preferred_trains": [],
                                    "auto_debit": False,
                                    "max_budget_limit": None,
                                }
                            )
                        }
                    }
                ]
            }
            return resp

        with patch("src.llm.providers.requests.post", side_effect=fake_post):
            job = mgr.plan_and_create(
                "Please arrange 2nd AC tatkal tomorrow heading to Patna starting at New Delhi",
                now_ist=fixed_now,
            )
            assert job.origin_code == "NDLS"
            assert job.destination_code == "PNBE"
            assert job.travel_class == "2A"
            assert job.status == "SCHEDULED"
            assert any("Planner LLM used: hermes:hermes3:8b" in n for n in job.notes)

            # Verify SWE-Agent coder role also runs purely on local Hermes without any API key
            coder_gw = ModelGateway(role="coder", settings_store=settings)
            coder_resp = coder_gw.generate(role="coder", system="sys", user="fix bug")
            assert coder_resp.raw["backend"] == "hermes"
            assert coder_resp.raw["model"] == "hermes3:8b"

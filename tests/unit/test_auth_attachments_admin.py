"""Unit tests for persistent reload sessions, Google OAuth, email attachments, and Admin Users Activity panel."""
import base64
import json
from unittest.mock import MagicMock, Mock, patch

from fastapi.testclient import TestClient

import src.api.auth as auth_mod
from src.api import routes as api_routes
from src.api.auth import UserSessionManager
from src.api.main import app
from src.observability.activity_tracker import UserActivityStore
from src.tools.connectors.mail_connector import (
    MailConnector,
    resolve_email_attachments,
    save_uploaded_attachment,
)


class TestPersistentSessionAndGoogleOAuth:
    def test_signing_secret_persists_across_restarts(self, tmp_path, monkeypatch):
        monkeypatch.delenv("AGENTIC_AUTH_SECRET", raising=False)
        secret_file = tmp_path / ".auth_secret"
        monkeypatch.setattr(auth_mod, "DEFAULT_SECRET_PATH", secret_file)
        monkeypatch.setattr(auth_mod, "_CACHED_FILE_SECRET", None)

        um1 = UserSessionManager(store_path=tmp_path / "users.json")
        user = um1.signup("Alice", "alice@example.com", "Secret123!")
        token = um1.create_session_token(user)

        # Simulate process/uvicorn restart clearing in-memory cached secret
        monkeypatch.setattr(auth_mod, "_CACHED_FILE_SECRET", None)
        um2 = UserSessionManager(store_path=tmp_path / "users.json")
        verified = um2.verify_session_token(token)
        assert verified is not None
        assert verified["email"] == "alice@example.com"
        assert secret_file.exists()

    def test_google_oauth_flow_signs_in_and_sets_persistent_cookie(self, tmp_path, monkeypatch):
        monkeypatch.setenv("GOOGLE_CLIENT_ID", "test-client-id")
        monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "test-client-secret")
        um = UserSessionManager(store_path=tmp_path / "users.json")
        act = UserActivityStore(store_path=tmp_path / "activity.json")
        monkeypatch.setattr(api_routes, "user_manager", um)
        monkeypatch.setattr(api_routes, "activity_store", act)

        client = TestClient(app)
        status_resp = client.get("/api/auth/google/status")
        assert status_resp.status_code == 200
        assert status_resp.json()["configured"] is True

        start_resp = client.get("/api/auth/google/start", follow_redirects=False)
        assert start_resp.status_code == 302
        location = start_resp.headers["location"]
        assert "accounts.google.com/o/oauth2/v2/auth" in location
        state_cookie = start_resp.cookies.get(auth_mod.OAUTH_STATE_COOKIE_NAME)
        assert state_cookie

        token_mock = Mock()
        token_mock.raise_for_status = Mock()
        token_mock.json.return_value = {"access_token": "goog-access-token"}

        userinfo_mock = Mock()
        userinfo_mock.raise_for_status = Mock()
        userinfo_mock.json.return_value = {
            "email": "vasu.google@example.com",
            "name": "Vasu Google",
            "email_verified": True,
        }

        with (
            patch("src.api.routes.requests.post", return_value=token_mock),
            patch("src.api.routes.requests.get", return_value=userinfo_mock),
        ):
            cb_resp = client.get(
                f"/api/auth/google/callback?code=authcode123&state={state_cookie}",
                follow_redirects=False,
            )
        assert cb_resp.status_code == 302
        assert cb_resp.headers["location"] == "/"

        # Subsequent /api/auth/me works cleanly (persisted cookie across reload)
        me_resp = client.get("/api/auth/me")
        assert me_resp.status_code == 200
        assert me_resp.json()["user"]["email"] == "vasu.google@example.com"


class TestEmailAttachments:
    def test_upload_and_smtp_multipart_image_and_file_attachments(self, tmp_path, monkeypatch):
        att_dir = tmp_path / "attachments"
        monkeypatch.setattr("src.tools.connectors.mail_connector.DEFAULT_ATTACHMENTS_DIR", att_dir)
        monkeypatch.setattr(api_routes, "DEFAULT_ATTACHMENTS_DIR", att_dir)
        monkeypatch.setattr(
            api_routes,
            "save_uploaded_attachment",
            lambda filename, data, content_type=None: save_uploaded_attachment(
                filename=filename, data=data, content_type=content_type, attachments_dir=att_dir
            ),
        )

        client = TestClient(app)
        png_bytes = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDRfakeimagebytes"
        up_img = client.post(
            "/api/email/attachments",
            json={
                "filename": "photo.png",
                "content_type": "image/png",
                "content_base64": base64.b64encode(png_bytes).decode("ascii"),
            },
        )
        assert up_img.status_code == 200
        img_meta = up_img.json()
        assert img_meta["is_image"] is True
        assert img_meta["filename"] == "photo.png"

        doc_bytes = b"Invoice #101\nAmount: $420"
        up_doc = client.post(
            "/api/email/attachments",
            json={
                "filename": "report.txt",
                "content_type": "text/plain",
                "content_base64": base64.b64encode(doc_bytes).decode("ascii"),
            },
        )
        assert up_doc.status_code == 200
        doc_meta = up_doc.json()

        outbox = tmp_path / "outbox.jsonl"
        mail_tool = MailConnector(outbox_path=outbox)
        monkeypatch.setenv("EMAIL_PROVIDER", "smtp")
        monkeypatch.setenv("SMTP_HOST", "smtp.example.com")
        monkeypatch.setenv("SMTP_PORT", "587")

        mock_smtp_inst = MagicMock()
        mock_smtp_inst.sendmail.return_value = {}
        mock_smtp_cls = MagicMock()
        mock_smtp_cls.return_value.__enter__.return_value = mock_smtp_inst

        resolved = resolve_email_attachments(
            [
                {"attachment_id": img_meta["attachment_id"]},
                {"attachment_id": doc_meta["attachment_id"]},
            ],
            attachments_dir=att_dir,
        )
        assert len(resolved) == 2

        with (
            patch("src.tools.connectors.mail_connector.DEFAULT_ATTACHMENTS_DIR", att_dir),
            patch("src.tools.connectors.mail_connector.smtplib.SMTP", mock_smtp_cls),
        ):
            res = mail_tool.run(
                {
                    "to": "friend@example.com",
                    "subject": "Files Attached",
                    "body": "Hi Friend,\n\nPlease see attached image and report.\n\nBest regards,\nAlex",
                    "attachments": [
                        {"attachment_id": img_meta["attachment_id"]},
                        {"attachment_id": doc_meta["attachment_id"]},
                    ],
                }
            )
        assert res["status"] == "sent"
        assert len(res["attachments"]) == 2
        raw_mime = mock_smtp_inst.sendmail.call_args[0][2]
        assert "Content-Type: multipart/mixed" in raw_mime
        assert "photo.png" in raw_mime
        assert "report.txt" in raw_mime


class TestAdminUsersActivityPanel:
    def test_admin_panel_requires_admin_and_tracks_all_user_activity(self, tmp_path, monkeypatch):
        um = UserSessionManager(store_path=tmp_path / "users.json")
        act = UserActivityStore(store_path=tmp_path / "activity.json")
        monkeypatch.setattr(api_routes, "user_manager", um)
        monkeypatch.setattr(api_routes, "activity_store", act)

        admin_client = TestClient(app)
        # Unauthenticated blocked
        assert admin_client.get("/api/admin/users").status_code == 401

        # First user becomes admin
        s1 = admin_client.post(
            "/api/auth/signup",
            json={"name": "Vasu Admin", "email": "admin@example.com", "password": "Password1!"},
        )
        assert s1.status_code == 200
        assert s1.json()["user"]["role"] == "admin"

        # Second user becomes operator and cannot access admin panel
        op_client = TestClient(app)
        s2 = op_client.post(
            "/api/auth/signup",
            json={"name": "Operator Two", "email": "op@example.com", "password": "Password2!"},
        )
        assert s2.status_code == 200
        assert s2.json()["user"]["role"] == "operator"
        assert op_client.get("/api/admin/users").status_code == 403

        # Operator runs a workflow -> tracked under op@example.com
        r_resp = op_client.post(
            "/api/runs",
            json={"goal": "write good morning message", "recipient_email": "friend@example.com", "require_email_approval": True},
        )
        assert r_resp.status_code == 200

        # Admin inspects all users and activity
        users_resp = admin_client.get("/api/admin/users")
        assert users_resp.status_code == 200
        users_by_email = {u["email"]: u for u in users_resp.json()["users"]}
        assert "admin@example.com" in users_by_email
        assert "op@example.com" in users_by_email
        assert users_by_email["op@example.com"]["stats"]["workflows"] >= 1
        assert "write good morning message" in users_by_email["op@example.com"]["current_activity"]["summary"]

        feed_resp = admin_client.get("/api/admin/activity?email=op@example.com")
        assert feed_resp.status_code == 200
        assert any(e["action"] == "workflow_run" for e in feed_resp.json()["events"])

        # Admin user CRUD: create, change role / reset password, delete (self-delete blocked)
        create_u = admin_client.post(
            "/api/admin/users",
            json={"name": "New Member", "email": "member@example.com", "password": "Password9!", "role": "user"},
        )
        assert create_u.status_code == 200
        assert create_u.json()["user"]["role"] == "user"

        upd_u = admin_client.patch(
            "/api/admin/users/member@example.com",
            json={"role": "operator"},
        )
        assert upd_u.status_code == 200
        assert upd_u.json()["user"]["role"] == "operator"

        assert admin_client.delete("/api/admin/users/admin@example.com").status_code == 400
        assert admin_client.delete("/api/admin/users/member@example.com").status_code == 200

    def test_github_token_persists_across_refresh_and_restart(self, tmp_path, monkeypatch):
        secret_file = tmp_path / ".auth_secret"
        monkeypatch.setattr(auth_mod, "DEFAULT_SECRET_PATH", secret_file)
        monkeypatch.setattr(auth_mod, "_CACHED_FILE_SECRET", None)
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)

        um = UserSessionManager(store_path=tmp_path / "users.json")
        monkeypatch.setattr(api_routes, "user_manager", um)

        client = TestClient(app)
        s = client.post(
            "/api/auth/signup",
            json={"name": "Dev User", "email": "dev@example.com", "password": "Password1!"},
        )
        assert s.status_code == 200

        gh_ok = Mock()
        gh_ok.status_code = 200
        gh_ok.headers = {"X-OAuth-Scopes": "repo"}
        gh_ok.json.return_value = {
            "login": "vaasu2906",
            "name": "Vasu",
            "avatar_url": "",
            "html_url": "https://github.com/vaasu2906",
        }
        with patch("src.agents.specialized.swe_agent.requests.get", return_value=gh_ok):
            save_resp = client.post(
                "/api/swe/user",
                json={"github_token": "ghp_real_test_token_123456", "save": True},
            )
            assert save_resp.status_code == 200
            assert save_resp.json()["authenticated"] is True
            assert save_resp.json()["saved_on_server"] is True
            assert "ghp_real_test_token" not in save_resp.text

            # Sealed on disk, not plaintext
            raw_vault = (tmp_path / "github_tokens.json").read_text(encoding="utf-8")
            assert "ghp_real_test_token_123456" not in raw_vault

            # Simulate restart + page refresh GET /api/swe/user
            um2 = UserSessionManager(store_path=tmp_path / "users.json")
            monkeypatch.setattr(api_routes, "user_manager", um2)
            get_resp = client.get("/api/swe/user")
            assert get_resp.status_code == 200
            assert get_resp.json()["authenticated"] is True
            assert get_resp.json()["login"] == "vaasu2906"
            assert get_resp.json()["saved_on_server"] is True

        del_resp = client.delete("/api/swe/user/token")
        assert del_resp.status_code == 200
        after_clear = client.get("/api/swe/user")
        assert after_clear.json()["authenticated"] is False

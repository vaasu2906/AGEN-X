"""Unit tests for pluggable LLM providers, Hermes provider routing, and runtime settings."""
from unittest.mock import Mock, patch

import pytest

from fastapi.testclient import TestClient

from src.api.main import app
from src.llm.gateway import ModelGateway
from src.llm.providers import LLMSettingsStore, check_ollama_status, start_local_ollama


class TestPluggableLLMProviders:
    def test_hermes_provider_routes_to_ollama_by_default(self, tmp_path):
        store = LLMSettingsStore(store_path=tmp_path / "llm.json")
        store.update({"active_provider": "hermes", "hermes_model": "hermes3:8b"})
        gw = ModelGateway(role="planner", settings_store=store)

        mock_resp = Mock()
        mock_resp.raise_for_status = Mock()
        mock_resp.json.return_value = {"choices": [{"message": {"content": "Hermes response"}}]}
        with patch("requests.post", return_value=mock_resp) as mock_post:
            res = gw.complete(system="sys", user="hello")

        assert res.text == "Hermes response"
        assert res.raw["backend"] == "hermes"
        assert mock_post.call_args.kwargs["json"]["model"] == "hermes3:8b"

    def test_hermes_provider_uses_custom_hermes_base_url_and_key(self, tmp_path):
        store = LLMSettingsStore(store_path=tmp_path / "llm.json")
        store.update({
            "active_provider": "hermes",
            "hermes_base_url": "https://hermes.example.invalid/v1",
            "hermes_model": "Hermes-3-Llama-3.1-70B",
            "hermes_api_key": "test-hermes-key",
        })
        gw = ModelGateway(role="planner", settings_store=store)

        mock_resp = Mock()
        mock_resp.raise_for_status = Mock()
        mock_resp.json.return_value = {"choices": [{"message": {"content": "Hosted Hermes ok"}}]}
        with patch("requests.post", return_value=mock_resp) as mock_post:
            res = gw.complete(system="sys", user="hello")

        assert res.text == "Hosted Hermes ok"
        assert mock_post.call_args.args[0] == "https://hermes.example.invalid/v1/chat/completions"
        assert mock_post.call_args.kwargs["headers"]["Authorization"] == "Bearer test-hermes-key"
        # Ensure API key is NOT persisted to disk JSON
        raw_saved = (tmp_path / "llm.json").read_text(encoding="utf-8")
        assert "test-hermes-key" not in raw_saved

    def test_openai_compatible_provider_selectable(self, tmp_path):
        store = LLMSettingsStore(store_path=tmp_path / "llm.json")
        store.update({
            "active_provider": "openai_compatible",
            "openai_base_url": "https://api.example.invalid/v1",
            "openai_model": "custom-model-v1",
            "openai_api_key": "sk-test-placeholder",
        })
        gw = ModelGateway(role="planner", settings_store=store)

        mock_resp = Mock()
        mock_resp.raise_for_status = Mock()
        mock_resp.json.return_value = {"choices": [{"message": {"content": "OpenAI compat ok"}}]}
        with patch("requests.post", return_value=mock_resp) as mock_post:
            res = gw.chat([{"role": "user", "content": "hi"}])

        assert res.text == "OpenAI compat ok"
        assert mock_post.call_args.kwargs["json"]["model"] == "custom-model-v1"

    def test_streaming_chat_yields_deltas(self, tmp_path):
        store = LLMSettingsStore(store_path=tmp_path / "llm.json")
        store.update({"active_provider": "hermes"})
        gw = ModelGateway(role="planner", settings_store=store)

        mock_resp = Mock()
        mock_resp.__enter__ = Mock(return_value=mock_resp)
        mock_resp.__exit__ = Mock(return_value=False)
        mock_resp.raise_for_status = Mock()
        mock_resp.iter_lines.return_value = [
            'data: {"choices": [{"delta": {"content": "Hello "}}]}',
            'data: {"choices": [{"delta": {"content": "world!"}}]}',
            "data: [DONE]",
        ]
        with patch("requests.post", return_value=mock_resp):
            chunks = list(gw.stream_chat([{"role": "user", "content": "hi"}]))

        assert "".join(chunks) == "Hello world!"

    def test_check_ollama_status_running_and_offline(self):
        mock_resp = Mock()
        mock_resp.raise_for_status = Mock()
        mock_resp.text = '{"models": [{"name": "hermes3:8b"}]}'
        mock_resp.json.return_value = {"models": [{"name": "hermes3:8b"}]}
        with patch("requests.get", return_value=mock_resp):
            st = check_ollama_status("http://localhost:11434/v1")
        assert st["running"] is True
        assert st["url"] == "http://127.0.0.1:11434"
        assert st["models"] == ["hermes3:8b"]
        assert st["hermes_ready"] is True

        with patch("requests.get", side_effect=OSError("connection refused")):
            down = check_ollama_status("http://127.0.0.1:11434/v1")
        assert down["running"] is False
        assert "ollama list" in down["check_command"]

    def test_start_local_ollama_spawns_detached_process(self):
        states = [
            {"running": False, "url": "http://127.0.0.1:11434", "models": []},
            {"running": True, "url": "http://127.0.0.1:11434", "models": ["hermes3:8b"], "hermes_ready": True},
        ]
        with patch("src.llm.providers.check_ollama_status", side_effect=states), \
             patch("src.llm.providers.shutil.which", return_value="ollama"), \
             patch("src.llm.providers.subprocess.Popen") as mock_popen, \
             patch("src.llm.providers.time.sleep"):
            res = start_local_ollama(wait_seconds=1.5)
        assert res["running"] is True
        mock_popen.assert_called_once()
        assert mock_popen.call_args.args[0] == ["ollama", "serve"]

    def test_ollama_status_api_route(self):
        client = TestClient(app)
        with patch("src.api.routes.check_ollama_status", return_value={"running": True, "models": ["hermes3:8b"]}):
            resp = client.get("/api/settings/ollama/status")
        assert resp.status_code == 200
        assert resp.json()["running"] is True

    def test_extract_json_handles_trailing_extra_data_and_prose(self):
        from src.llm.client import LLMClient

        raw = (
            "Here is the fix:\n```json\n"
            '{"target_file": "app.py", "reasoning": "fix", "edits": [{"file": "app.py", "search": "a", "replace": "b"}]}\n'
            "```\nNote: also see {\"extra\": 123} below."
        )
        parsed = LLMClient.extract_json(raw)
        assert parsed["target_file"] == "app.py"
        assert parsed["edits"][0]["replace"] == "b"

        trailing_comma = '{"target_file": "app.py", "edits": [{"file": "app.py", "search": "a", "replace": "b",},],}'
        assert LLMClient.extract_json(trailing_comma)["target_file"] == "app.py"

    def test_github_models_provider_routes_openai_compatible_with_pat(self, tmp_path, monkeypatch):
        from src.llm import providers as prov_mod

        monkeypatch.setattr(prov_mod, "_RUNTIME_KEYS", {})
        store = LLMSettingsStore(store_path=tmp_path / "llm.json")
        store.update({
            "active_provider": "github_models",
            "github_models_model": "openai/gpt-4o",
            "github_models_api_key": "ghp_test_token_value",
        })
        assert store.get().to_public_dict()["has_github_models_key"] is True
        raw_saved = (tmp_path / "llm.json").read_text(encoding="utf-8")
        assert "ghp_test_token_value" not in raw_saved

        gw = ModelGateway(role="coder", settings_store=store)
        mock_resp = Mock()
        mock_resp.raise_for_status = Mock()
        mock_resp.json.return_value = {"choices": [{"message": {"content": "GitHub Models ok"}}]}
        with patch("requests.post", return_value=mock_resp) as mock_post:
            res = gw.generate(role="coder", system="sys", user="fix issue")

        assert res.text == "GitHub Models ok"
        assert res.raw["backend"] == "github_models"
        assert mock_post.call_args.args[0] == "https://models.github.ai/inference/chat/completions"
        assert mock_post.call_args.kwargs["headers"]["Authorization"] == "Bearer ghp_test_token_value"
        assert mock_post.call_args.kwargs["json"]["model"] == "openai/gpt-4o"

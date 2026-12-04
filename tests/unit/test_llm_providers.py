"""Unit tests for pluggable LLM providers, Hermes provider routing, and runtime settings."""
from unittest.mock import Mock, patch

import pytest

from src.llm.gateway import ModelGateway
from src.llm.providers import LLMSettingsStore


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

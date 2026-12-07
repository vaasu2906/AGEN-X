"""
Pluggable LLM Gateway (Sovereign Model Layer + Multi-Provider Abstraction).

Supports role-routed local models (Hermes 3, Qwen2.5-Coder, DeepSeek-Coder-V2
via Ollama or vLLM) as well as selectable providers via config/settings:
- auto              (role-routed priority chain)
- hermes            (Nous Hermes via local Ollama/vLLM or hosted HERMES_BASE_URL)
- ollama            (Local Ollama OpenAI-compatible server)
- vllm              (Local vLLM OpenAI-compatible server)
- openai_compatible (Any OpenAI-compatible endpoint + key)
- anthropic         (Anthropic Claude via ANTHROPIC_API_KEY)
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Set, Tuple

import yaml

from src.llm.client import LLMClient, LLMResponse, LLMUnavailableError
from src.llm.providers import (
    check_ollama_status,
    get_provider_api_key,
    llm_settings_store,
    openai_compatible_chat,
    openai_compatible_stream,
)

logger = logging.getLogger("agentic.llm.gateway")

ROUTING_CONFIG_PATH = Path(__file__).resolve().parents[2] / "config" / "llm_routing.yaml"

Role = str  # "planner" | "critic" | "extractor" | "coder"

DEFAULT_ROUTES: Dict[str, Dict[str, Any]] = {
    "planner": {"model": "hermes3-70b", "fallback": "hermes3-8b", "max_tokens": 3000, "temperature": 0.2},
    "critic": {"model": "hermes3-70b", "fallback": "hermes3-8b", "max_tokens": 800, "temperature": 0.0},
    "extractor": {"model": "hermes3-8b", "fallback": None, "max_tokens": 1200, "temperature": 0.0},
    "coder": {"model": "qwen2.5-coder-32b", "fallback": "deepseek-coder-v2-lite", "max_tokens": 4000, "temperature": 0.1},
}

OLLAMA_TAGS: Dict[str, str] = {
    "hermes3-70b": "hermes3:70b",
    "hermes3-8b": "hermes3:8b",
    "llama3.2-1b": "llama3.2:1b",
    "qwen2.5-coder-32b": "qwen2.5-coder:32b",
    "deepseek-coder-v2-lite": "deepseek-coder-v2:lite",
}


def load_routing_config(path: Path | str = ROUTING_CONFIG_PATH) -> Dict[str, Dict[str, Any]]:
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
    except FileNotFoundError:
        return {role: dict(cfg) for role, cfg in DEFAULT_ROUTES.items()}

    routes: Dict[str, Dict[str, Any]] = {role: dict(cfg) for role, cfg in DEFAULT_ROUTES.items()}
    for role, cfg in data.items():
        routes[role] = {**routes.get(role, {}), **(cfg or {})}
    return routes


@dataclass
class Substitution:
    role: str
    requested_model: str
    used_model: str
    backend: str
    reason: str

    def __str__(self) -> str:  # pragma: no cover - cosmetic
        return (
            f"[{self.role}] wanted {self.requested_model!r}, used "
            f"{self.used_model!r} on {self.backend} ({self.reason})"
        )


class ModelGateway:
    """Unified provider abstraction supporting single-turn, multi-turn chat, and streaming."""

    def __init__(
        self,
        role: Role = "planner",
        routing_path: Path | str = ROUTING_CONFIG_PATH,
        ollama_base_url: Optional[str] = None,
        vllm_base_url: Optional[str] = None,
        backend_priority: Optional[List[str]] = None,
        request_timeout: float = 240.0,
        allow_cloud_fallback: Optional[bool] = None,
        provider: Optional[str] = None,
        settings_store: Optional[Any] = None,
    ):
        self.role = role
        self.routes = load_routing_config(routing_path)
        self.settings_store = settings_store or llm_settings_store
        cfg = self.settings_store.get()

        self.ollama_base_url = ollama_base_url or os.environ.get(
            "OLLAMA_BASE_URL", cfg.ollama_base_url
        )
        self.vllm_base_url = vllm_base_url or os.environ.get(
            "VLLM_BASE_URL", cfg.vllm_base_url
        )
        self._explicit_backend_priority = backend_priority is not None
        self.backend_priority = [
            b.strip()
            for b in (
                backend_priority
                or os.environ.get("LLM_BACKEND_PRIORITY", "ollama,vllm,anthropic").split(",")
            )
            if b.strip()
        ]
        self.request_timeout = request_timeout
        if allow_cloud_fallback is None:
            allow_cloud_fallback = (
                os.environ.get("AGENTIC_ALLOW_CLOUD_FALLBACK", "0") == "1"
                or cfg.allow_cloud_fallback
            )
        self.allow_cloud_fallback = allow_cloud_fallback
        self._explicit_provider = provider

        self.last_substitution: Optional[Substitution] = None
        self._anthropic_clients: Dict[str, LLMClient] = {}

    def _active_provider(self) -> str:
        if self._explicit_provider:
            return self._explicit_provider.strip().lower()
        if self._explicit_backend_priority:
            return "auto"
        env_prov = os.environ.get("LLM_PROVIDER")
        if env_prov:
            return env_prov.strip().lower()
        return self.settings_store.get().active_provider

    def is_available(self) -> bool:
        try:
            self.generate(self.role, system="ping", user="ping", max_tokens=1)
            return True
        except LLMUnavailableError:
            return False

    def complete(
        self,
        system: str,
        user: str,
        max_tokens: Optional[int] = None,
        temperature: Optional[float] = None,
    ) -> LLMResponse:
        return self.generate(self.role, system, user, max_tokens=max_tokens, temperature=temperature)

    @staticmethod
    def extract_json(text: str) -> Dict[str, Any]:
        return LLMClient.extract_json(text)

    def generate(
        self,
        role: Role,
        system: str,
        user: str,
        max_tokens: Optional[int] = None,
        temperature: Optional[float] = None,
        schema: Optional[Dict[str, Any]] = None,
    ) -> LLMResponse:
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        return self.chat(
            messages=messages,
            role=role,
            max_tokens=max_tokens,
            temperature=temperature,
            schema=schema,
        )

    def chat(
        self,
        messages: List[Dict[str, str]],
        role: Optional[Role] = None,
        max_tokens: Optional[int] = None,
        temperature: Optional[float] = None,
        schema: Optional[Dict[str, Any]] = None,
    ) -> LLMResponse:
        effective_role = role or self.role
        route = self.routes.get(effective_role) or DEFAULT_ROUTES.get(effective_role) or DEFAULT_ROUTES["planner"]
        cfg = self.settings_store.get()

        resolved_max_tokens = (
            max_tokens if max_tokens is not None else route.get("max_tokens", cfg.max_tokens)
        )
        resolved_temperature = (
            temperature if temperature is not None else route.get("temperature", cfg.temperature)
        )

        candidates = self._candidate_calls(effective_role)
        errors: List[str] = []
        dead_backends_this_call: Set[str] = set()

        for backend, model, is_fallback in candidates:
            if backend in dead_backends_this_call:
                continue

            try:
                text = self._dispatch_messages(
                    backend, model, messages, resolved_max_tokens, resolved_temperature, schema
                )
            except Exception as e:  # noqa: BLE001
                err_str = str(e)
                errors.append(f"{backend}:{model} -> {err_str}")
                if "connection" in err_str.lower() or "refused" in err_str.lower():
                    dead_backends_this_call.add(backend)
                continue

            if is_fallback:
                self.last_substitution = Substitution(
                    role=effective_role,
                    requested_model=route.get("model", "?"),
                    used_model=model,
                    backend=backend,
                    reason="primary model/backend unavailable",
                )
                logger.warning("LLM gateway substitution: %s", self.last_substitution)
            return LLMResponse(text=text, raw={"backend": backend, "model": model, "role": effective_role})

        raise LLMUnavailableError(
            f"No reachable model for role '{effective_role}'. Tried: {'; '.join(errors) or 'nothing configured'}. "
            "Configure Ollama/vLLM, Hermes, an OpenAI-compatible endpoint, or Anthropic in Settings/.env."
        )

    def stream_chat(
        self,
        messages: List[Dict[str, str]],
        role: Optional[Role] = None,
        max_tokens: Optional[int] = None,
        temperature: Optional[float] = None,
    ) -> Iterator[str]:
        effective_role = role or self.role
        route = self.routes.get(effective_role) or DEFAULT_ROUTES.get(effective_role) or DEFAULT_ROUTES["planner"]
        cfg = self.settings_store.get()

        resolved_max_tokens = max_tokens if max_tokens is not None else route.get("max_tokens", cfg.max_tokens)
        resolved_temperature = temperature if temperature is not None else route.get("temperature", cfg.temperature)
        candidates = self._candidate_calls(effective_role)
        errors: List[str] = []

        for backend, model, _ in candidates:
            try:
                if backend in ("ollama", "vllm", "openai_compatible", "github_models", "hermes"):
                    base_url, resolved_model, api_key = self._resolve_openai_target(backend, model)
                    yield from openai_compatible_stream(
                        base_url=base_url,
                        model=resolved_model,
                        messages=messages,
                        max_tokens=resolved_max_tokens,
                        temperature=resolved_temperature,
                        api_key=api_key,
                        timeout=self.request_timeout,
                    )
                    return
                if backend == "anthropic":
                    text = self._call_anthropic_messages(
                        model, messages, resolved_max_tokens, resolved_temperature
                    )
                    for i in range(0, len(text), 48):
                        yield text[i : i + 48]
                    return
            except Exception as e:
                errors.append(f"{backend}:{model} -> {e}")
                continue

        raise LLMUnavailableError(f"Streaming failed for all backends: {'; '.join(errors)}")

    # -- internals --------------------------------------------------------

    def _append_installed_ollama_fallbacks(
        self, calls: List[Tuple[str, str, bool]], exclude_hermes: bool = False
    ) -> List[Tuple[str, str, bool]]:
        """Adds locally pulled Ollama models as runtime fallbacks outside pytest."""
        if "PYTEST_CURRENT_TEST" in os.environ:
            return calls
        st = check_ollama_status(self.ollama_base_url)
        if not st.get("running"):
            return calls
        seen = {(b, OLLAMA_TAGS.get(m, m)) for b, m, _ in calls}
        # Prefer lighter models (e.g. 1b/3b) first when falling back after a heavier model fails
        installed = sorted(
            st.get("models") or [],
            key=lambda name: (0 if any(sz in name.lower() for sz in ("1b", "3b", "mini", "nano")) else 1, name),
        )
        for inst in installed:
            if exclude_hermes and "hermes" in inst.lower():
                continue
            if ("ollama", inst) not in seen and ("hermes", inst) not in seen:
                calls.append(("ollama", inst, True))
                seen.add(("ollama", inst))
        return calls

    def _candidate_calls(self, role: Role) -> List[Tuple[str, str, bool]]:
        active = self._active_provider()
        cfg = self.settings_store.get()
        custom_model = (os.environ.get("LLM_MODEL") or cfg.model or "").strip()

        if active == "hermes":
            hermes_model = custom_model or os.environ.get("HERMES_MODEL") or cfg.hermes_model or "hermes3:8b"
            calls = [("hermes", hermes_model, False)]
            hermes_base = (os.environ.get("HERMES_BASE_URL") or cfg.hermes_base_url or "").strip()
            if not hermes_base:
                self._append_installed_ollama_fallbacks(calls)
            return calls
        if active == "ollama":
            route = self.routes.get(role) or DEFAULT_ROUTES.get(role) or DEFAULT_ROUTES["planner"]
            m = custom_model or route.get("model") or "hermes3-8b"
            fb = route.get("fallback")
            calls = [("ollama", m, False)]
            if fb and not custom_model:
                calls.append(("ollama", fb, True))
            self._append_installed_ollama_fallbacks(calls, exclude_hermes=(role == "coder"))
            return calls
        if active == "vllm":
            route = self.routes.get(role) or DEFAULT_ROUTES.get(role) or DEFAULT_ROUTES["planner"]
            m = custom_model or route.get("model") or "hermes3-8b"
            return [("vllm", m, False)]
        if active == "openai_compatible":
            m = custom_model or os.environ.get("OPENAI_MODEL") or cfg.openai_model or "gpt-4o-mini"
            return [("openai_compatible", m, False)]
        if active == "github_models":
            m = (
                custom_model
                or os.environ.get("GITHUB_MODELS_MODEL")
                or cfg.github_models_model
                or "openai/gpt-4o-mini"
            )
            return [("github_models", m, False)]
        if active == "anthropic":
            m = custom_model or os.environ.get("AGENTIC_DEFAULT_MODEL") or cfg.anthropic_model or "claude-sonnet-4-6"
            return [("anthropic", m, False)]

        route = self.routes.get(role) or DEFAULT_ROUTES.get(role)
        if route is None:
            raise LLMUnavailableError(f"No routing entry for role '{role}'.")

        primary = route.get("model")
        fallback = route.get("fallback")
        calls: List[Tuple[str, str, bool]] = []

        for backend in self.backend_priority:
            if backend in ("ollama", "vllm") and primary:
                calls.append((backend, primary, False))
        for backend in self.backend_priority:
            if backend in ("ollama", "vllm") and fallback:
                calls.append((backend, fallback, True))
        if (
            role != "coder"
            and "ollama" in self.backend_priority
            and ("ollama", "hermes3-8b", False) not in calls
            and ("ollama", "hermes3-8b", True) not in calls
        ):
            calls.append(("ollama", "hermes3-8b", True))
        if "ollama" in self.backend_priority:
            self._append_installed_ollama_fallbacks(calls, exclude_hermes=(role == "coder"))
        if "openai_compatible" in self.backend_priority and get_provider_api_key("openai_compatible"):
            calls.append(("openai_compatible", os.environ.get("OPENAI_MODEL", cfg.openai_model), True))
        if (
            self.allow_cloud_fallback
            and (get_provider_api_key("github_models") or getattr(self, "_runtime_github_token", None))
        ):
            calls.append(
                (
                    "github_models",
                    os.environ.get("GITHUB_MODELS_MODEL", cfg.github_models_model),
                    True,
                )
            )
        if "anthropic" in self.backend_priority and self.allow_cloud_fallback:
            calls.append(("anthropic", os.environ.get("AGENTIC_DEFAULT_MODEL", cfg.anthropic_model), True))

        return calls

    def _resolve_openai_target(self, backend: str, model: str) -> Tuple[str, str, Optional[str]]:
        cfg = self.settings_store.get()
        if backend == "ollama":
            base = os.environ.get("OLLAMA_BASE_URL") or cfg.ollama_base_url or self.ollama_base_url
            return base, OLLAMA_TAGS.get(model, model), None
        if backend == "vllm":
            base = os.environ.get("VLLM_BASE_URL") or cfg.vllm_base_url or self.vllm_base_url
            return base, model, None
        if backend == "hermes":
            hermes_base = (os.environ.get("HERMES_BASE_URL") or cfg.hermes_base_url or "").strip()
            if hermes_base:
                return hermes_base, model, get_provider_api_key("hermes")
            ollama_base = os.environ.get("OLLAMA_BASE_URL") or cfg.ollama_base_url or self.ollama_base_url
            return ollama_base, OLLAMA_TAGS.get(model, model), None
        if backend == "openai_compatible":
            base = os.environ.get("OPENAI_BASE_URL") or cfg.openai_base_url
            api_key = get_provider_api_key("openai_compatible")
            if not api_key and "localhost" not in base and "127.0.0.1" not in base:
                raise LLMUnavailableError("OPENAI_API_KEY not configured for remote OpenAI-compatible provider.")
            return base, model, api_key
        if backend == "github_models":
            base = (
                os.environ.get("GITHUB_MODELS_BASE_URL")
                or cfg.github_models_base_url
                or "https://models.github.ai/inference"
            )
            api_key = get_provider_api_key("github_models") or getattr(self, "_runtime_github_token", None)
            if not api_key:
                raise LLMUnavailableError(
                    "GitHub token not configured for GitHub Models (set GITHUB_MODELS_TOKEN/GITHUB_TOKEN or paste PAT in Settings)."
                )
            return base, model, api_key
        raise LLMUnavailableError(f"Unknown OpenAI-compatible backend '{backend}'.")

    def _dispatch(
        self,
        backend: str,
        model: str,
        system: str,
        user: str,
        max_tokens: int,
        temperature: float,
        schema: Optional[Dict[str, Any]],
    ) -> str:
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        return self._dispatch_messages(backend, model, messages, max_tokens, temperature, schema)

    def _dispatch_messages(
        self,
        backend: str,
        model: str,
        messages: List[Dict[str, str]],
        max_tokens: int,
        temperature: float,
        schema: Optional[Dict[str, Any]],
    ) -> str:
        if backend in ("ollama", "vllm", "hermes", "openai_compatible", "github_models"):
            base_url, resolved_model, api_key = self._resolve_openai_target(backend, model)
            return openai_compatible_chat(
                base_url=base_url,
                model=resolved_model,
                messages=messages,
                max_tokens=max_tokens,
                temperature=temperature,
                api_key=api_key,
                timeout=self.request_timeout,
            )
        if backend == "anthropic":
            return self._call_anthropic_messages(model, messages, max_tokens, temperature)
        raise LLMUnavailableError(f"Unknown backend '{backend}'.")

    def _call_anthropic_messages(
        self,
        model: str,
        messages: List[Dict[str, str]],
        max_tokens: int,
        temperature: float,
    ) -> str:
        api_key = get_provider_api_key("anthropic")
        client = self._anthropic_clients.get(model)
        if client is None or (api_key and client.api_key != api_key):
            client = LLMClient(model=model, api_key=api_key)
            self._anthropic_clients[model] = client
        if not client.is_available():
            raise LLMUnavailableError("ANTHROPIC_API_KEY not set; Anthropic provider unavailable.")
        system_parts = [m["content"] for m in messages if m["role"] == "system"]
        user_parts = [f"{m['role'].upper()}: {m['content']}" for m in messages if m["role"] != "system"]
        system_prompt = "\n\n".join(system_parts)
        user_prompt = user_parts[0].replace("USER: ", "", 1) if len(user_parts) == 1 else "\n\n".join(user_parts)
        response = client.complete(
            system=system_prompt, user=user_prompt, max_tokens=max_tokens, temperature=temperature
        )
        return response.text

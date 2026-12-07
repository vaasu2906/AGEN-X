"""
Pluggable LLM Provider abstraction & runtime configuration store.

Supports:
- hermes            (Nous Hermes via local Ollama/vLLM or hosted OpenAI-compatible HERMES_BASE_URL)
- ollama            (Local Ollama OpenAI-compatible server)
- vllm              (Local vLLM OpenAI-compatible server)
- openai_compatible (Any OpenAI-compatible REST endpoint + bearer key)
- anthropic         (Anthropic Claude Messages API)
- auto              (Role-routed Sovereign Model Layer priority chain)

API keys are read strictly from environment variables (or held in process
memory for the active session, never written to disk or echoed back over HTTP).
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

import requests

DATA_DIR = Path(__file__).resolve().parents[2] / "data"
DEFAULT_LLM_SETTINGS_PATH = DATA_DIR / "llm_settings.json"

SUPPORTED_PROVIDERS = ("auto", "hermes", "ollama", "vllm", "openai_compatible", "github_models", "anthropic")


@dataclass
class LLMProviderConfig:
    active_provider: str = "auto"
    model: str = ""
    ollama_base_url: str = "http://localhost:11434/v1"
    vllm_base_url: str = "http://localhost:8000/v1"
    hermes_base_url: str = ""
    hermes_model: str = "hermes3:8b"
    openai_base_url: str = "https://api.openai.com/v1"
    openai_model: str = "gpt-4o-mini"
    github_models_base_url: str = "https://models.github.ai/inference"
    github_models_model: str = "openai/gpt-4o-mini"
    anthropic_model: str = "claude-sonnet-4-6"
    allow_cloud_fallback: bool = False
    temperature: float = 0.2
    max_tokens: int = 3000
    # Multi-Model & Multimodal RAG configuration
    rag_embedding_provider: str = "auto"
    rag_embedding_model: str = "nomic-embed-text"
    rag_vision_provider: str = "auto"
    rag_vision_model: str = "llava"
    rag_rerank_enabled: bool = False
    rag_rerank_model: str = "hermes3:8b"

    def to_public_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["has_openai_key"] = bool(os.environ.get("OPENAI_API_KEY") or _RUNTIME_KEYS.get("openai_api_key"))
        data["has_hermes_key"] = bool(os.environ.get("HERMES_API_KEY") or _RUNTIME_KEYS.get("hermes_api_key"))
        data["has_github_models_key"] = bool(
            os.environ.get("GITHUB_MODELS_TOKEN")
            or os.environ.get("GITHUB_TOKEN")
            or _RUNTIME_KEYS.get("github_models_api_key")
        )
        data["has_anthropic_key"] = bool(
            os.environ.get("ANTHROPIC_API_KEY") or _RUNTIME_KEYS.get("anthropic_api_key")
        )
        data["supported_providers"] = list(SUPPORTED_PROVIDERS)
        data["supported_embedding_providers"] = [
            "auto",
            "local",
            "ollama",
            "vllm",
            "hermes",
            "openai_compatible",
        ]
        data["supported_vision_providers"] = [
            "auto",
            "ollama",
            "openai_compatible",
            "anthropic",
            "disabled",
        ]
        return data


# Session-memory API key overrides (never persisted to disk)
_RUNTIME_KEYS: Dict[str, str] = {}


class LLMSettingsStore:
    """Thread-safe configuration store for switching LLM providers at runtime."""

    def __init__(self, store_path: Path | str = DEFAULT_LLM_SETTINGS_PATH):
        self.store_path = Path(store_path)
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._config = self._from_env()
        self._load()

    @staticmethod
    def _from_env() -> LLMProviderConfig:
        return LLMProviderConfig(
            active_provider=(os.environ.get("LLM_PROVIDER") or "auto").strip().lower(),
            model=(os.environ.get("LLM_MODEL") or "").strip(),
            ollama_base_url=os.environ.get("OLLAMA_BASE_URL", "http://localhost:11434/v1"),
            vllm_base_url=os.environ.get("VLLM_BASE_URL", "http://localhost:8000/v1"),
            hermes_base_url=os.environ.get("HERMES_BASE_URL", ""),
            hermes_model=os.environ.get("HERMES_MODEL", "hermes3:8b"),
            openai_base_url=os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1"),
            openai_model=os.environ.get("OPENAI_MODEL", "gpt-4o-mini"),
            github_models_base_url=os.environ.get(
                "GITHUB_MODELS_BASE_URL", "https://models.github.ai/inference"
            ),
            github_models_model=os.environ.get("GITHUB_MODELS_MODEL", "openai/gpt-4o-mini"),
            anthropic_model=os.environ.get("AGENTIC_DEFAULT_MODEL", "claude-sonnet-4-6"),
            allow_cloud_fallback=os.environ.get("AGENTIC_ALLOW_CLOUD_FALLBACK", "0") == "1",
            rag_embedding_provider=(os.environ.get("RAG_EMBEDDING_PROVIDER") or "auto").strip().lower(),
            rag_embedding_model=(os.environ.get("RAG_EMBEDDING_MODEL") or "nomic-embed-text").strip(),
            rag_vision_provider=(os.environ.get("RAG_VISION_PROVIDER") or "auto").strip().lower(),
            rag_vision_model=(os.environ.get("RAG_VISION_MODEL") or "llava").strip(),
            rag_rerank_enabled=os.environ.get("RAG_RERANK_ENABLED", "0") == "1",
            rag_rerank_model=(os.environ.get("RAG_RERANK_MODEL") or "hermes3:8b").strip(),
        )

    def _load(self) -> None:
        if not self.store_path.exists():
            return
        try:
            data = json.loads(self.store_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                known = {f.name for f in LLMProviderConfig.__dataclass_fields__.values()}  # type: ignore[attr-defined]
                for k, v in data.items():
                    if k in known and v is not None:
                        setattr(self._config, k, v)
        except Exception:
            pass

    def get(self) -> LLMProviderConfig:
        with self._lock:
            return LLMProviderConfig(**asdict(self._config))

    def update(self, patch: Dict[str, Any]) -> LLMProviderConfig:
        with self._lock:
            if "active_provider" in patch and patch["active_provider"]:
                prov = str(patch["active_provider"]).strip().lower()
                if prov not in SUPPORTED_PROVIDERS:
                    raise ValueError(f"Unsupported LLM provider '{prov}'. Expected one of {SUPPORTED_PROVIDERS}")
                self._config.active_provider = prov

            for field_name in (
                "model",
                "ollama_base_url",
                "vllm_base_url",
                "hermes_base_url",
                "hermes_model",
                "openai_base_url",
                "openai_model",
                "github_models_base_url",
                "github_models_model",
                "anthropic_model",
                "rag_embedding_provider",
                "rag_embedding_model",
                "rag_vision_provider",
                "rag_vision_model",
                "rag_rerank_model",
            ):
                if field_name in patch and patch[field_name] is not None:
                    setattr(self._config, field_name, str(patch[field_name]).strip())

            if "allow_cloud_fallback" in patch and patch["allow_cloud_fallback"] is not None:
                self._config.allow_cloud_fallback = bool(patch["allow_cloud_fallback"])
            if "rag_rerank_enabled" in patch and patch["rag_rerank_enabled"] is not None:
                self._config.rag_rerank_enabled = bool(patch["rag_rerank_enabled"])
            if "temperature" in patch and patch["temperature"] is not None:
                self._config.temperature = float(patch["temperature"])
            if "max_tokens" in patch and patch["max_tokens"] is not None:
                self._config.max_tokens = int(patch["max_tokens"])

            # Optional session-only API keys (stored ONLY in memory, never saved to JSON)
            for key_name in ("openai_api_key", "github_models_api_key", "hermes_api_key", "anthropic_api_key"):
                if key_name in patch and isinstance(patch[key_name], str) and patch[key_name].strip():
                    _RUNTIME_KEYS[key_name] = patch[key_name].strip()

            # Persist non-secret config
            tmp = self.store_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(asdict(self._config), indent=2), encoding="utf-8")
            tmp.replace(self.store_path)
            return LLMProviderConfig(**asdict(self._config))


llm_settings_store = LLMSettingsStore()


def get_provider_api_key(provider: str) -> Optional[str]:
    if provider == "openai_compatible":
        return _RUNTIME_KEYS.get("openai_api_key") or os.environ.get("OPENAI_API_KEY")
    if provider == "github_models":
        return (
            _RUNTIME_KEYS.get("github_models_api_key")
            or os.environ.get("GITHUB_MODELS_TOKEN")
            or os.environ.get("GITHUB_TOKEN")
        )
    if provider == "hermes":
        return (
            _RUNTIME_KEYS.get("hermes_api_key")
            or os.environ.get("HERMES_API_KEY")
            or _RUNTIME_KEYS.get("openai_api_key")
            or os.environ.get("OPENAI_API_KEY")
        )
    if provider == "anthropic":
        return _RUNTIME_KEYS.get("anthropic_api_key") or os.environ.get("ANTHROPIC_API_KEY")
    return None


def openai_compatible_chat(
    base_url: str,
    model: str,
    messages: List[Dict[str, str]],
    max_tokens: int,
    temperature: float,
    api_key: Optional[str] = None,
    timeout: float = 240.0,
) -> str:
    url = base_url.rstrip("/").replace("http://localhost:", "http://127.0.0.1:") + "/chat/completions"
    payload = {
        "model": model,
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": temperature,
    }
    if api_key:
        headers = {"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"}
        resp = requests.post(url, headers=headers, json=payload, timeout=(5.0, timeout))
    else:
        resp = requests.post(url, json=payload, timeout=(3.0, timeout))
    resp.raise_for_status()
    data = resp.json()
    return data["choices"][0]["message"]["content"]


def openai_compatible_stream(
    base_url: str,
    model: str,
    messages: List[Dict[str, str]],
    max_tokens: int,
    temperature: float,
    api_key: Optional[str] = None,
    timeout: float = 240.0,
) -> Iterator[str]:
    url = base_url.rstrip("/").replace("http://localhost:", "http://127.0.0.1:") + "/chat/completions"
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    payload = {
        "model": model,
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": temperature,
        "stream": True,
    }
    with requests.post(
        url, headers=headers, json=payload, stream=True, timeout=(2.0, timeout)
    ) as resp:
        resp.raise_for_status()
        for raw_line in resp.iter_lines(decode_unicode=True):
            if not raw_line:
                continue
            line = raw_line.strip()
            if not line.startswith("data:"):
                continue
            chunk_str = line[5:].strip()
            if chunk_str == "[DONE]":
                break
            try:
                chunk = json.loads(chunk_str)
                delta = chunk["choices"][0].get("delta") or {}
                content = delta.get("content")
                if content:
                    yield content
            except Exception:
                continue


def _ollama_root_url(base_url: Optional[str] = None) -> str:
    raw = (
        base_url
        or os.environ.get("OLLAMA_BASE_URL")
        or llm_settings_store.get().ollama_base_url
        or "http://127.0.0.1:11434/v1"
    )
    cleaned = raw.strip().replace("http://localhost:", "http://127.0.0.1:").rstrip("/")
    if cleaned.endswith("/v1"):
        cleaned = cleaned[:-3]
    return cleaned


def check_ollama_status(base_url: Optional[str] = None) -> Dict[str, Any]:
    """Probes local Ollama /api/tags and returns running status + pulled model names."""
    root = _ollama_root_url(base_url)
    try:
        resp = requests.get(f"{root}/api/tags", timeout=1.5)
        resp.raise_for_status()
        data = resp.json() if resp.text else {}
        models = [str(m.get("name")) for m in (data.get("models") or []) if m.get("name")]
        return {
            "running": True,
            "url": root,
            "models": models,
            "hermes_ready": any("hermes" in m.lower() for m in models),
            "check_command": f"ollama list  (or curl {root}/api/tags)",
        }
    except Exception as exc:
        return {
            "running": False,
            "url": root,
            "models": [],
            "hermes_ready": False,
            "error": str(exc),
            "check_command": f"ollama list  (or curl {root}/api/tags)",
        }


def start_local_ollama(base_url: Optional[str] = None, wait_seconds: float = 6.0) -> Dict[str, Any]:
    """Starts local `ollama serve` detached if installed and not already running."""
    status = check_ollama_status(base_url)
    if status.get("running"):
        return status

    exe = shutil.which("ollama")
    if not exe and os.name == "nt":
        local_app = os.environ.get("LOCALAPPDATA") or ""
        cand = Path(local_app) / "Programs" / "Ollama" / "ollama.exe"
        if cand.exists():
            exe = str(cand)
    if not exe:
        return {
            **status,
            "error": "Ollama executable was not found on PATH or in %LOCALAPPDATA%\\Programs\\Ollama.",
        }

    popen_kwargs: Dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
    }
    if os.name == "nt":
        detached = getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
        new_grp = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        no_win = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        popen_kwargs["creationflags"] = detached | new_grp | no_win

    try:
        subprocess.Popen([exe, "serve"], **popen_kwargs)
    except Exception as exc:
        return {**status, "error": f"Failed to start Ollama: {exc}"}

    deadline = time.time() + max(1.0, wait_seconds)
    while time.time() < deadline:
        time.sleep(0.5)
        st = check_ollama_status(base_url)
        if st.get("running"):
            return st
    return check_ollama_status(base_url)

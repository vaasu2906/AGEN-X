"""Application settings, environment variables, LLM & integration configurations."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

# Load variables from a .env file in the project root (if present) into
# the process environment before anything below reads os.environ.
PROJECT_ROOT = Path(__file__).resolve().parents[1]
load_dotenv(PROJECT_ROOT / ".env")
load_dotenv()


@dataclass
class Settings:
    # Sovereign Model Layer & Pluggable LLM Providers
    llm_provider: str = os.environ.get("LLM_PROVIDER", "auto")
    ollama_base_url: str = os.environ.get("OLLAMA_BASE_URL", "http://localhost:11434/v1")
    vllm_base_url: str = os.environ.get("VLLM_BASE_URL", "http://localhost:8000/v1")
    openai_base_url: str = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1")
    openai_api_key: str | None = os.environ.get("OPENAI_API_KEY")
    openai_model: str = os.environ.get("OPENAI_MODEL", "gpt-4o-mini")
    llm_backend_priority: str = os.environ.get(
        "LLM_BACKEND_PRIORITY", "ollama,vllm,openai_compatible,anthropic"
    )

    # Optional cloud fallback (Anthropic)
    allow_cloud_fallback: bool = os.environ.get("AGENTIC_ALLOW_CLOUD_FALLBACK", "0") == "1"
    anthropic_api_key: str | None = os.environ.get("ANTHROPIC_API_KEY")
    default_model: str = os.environ.get("AGENTIC_DEFAULT_MODEL", "claude-sonnet-4-6")
    max_replans: int = int(os.environ.get("AGENTIC_MAX_REPLANS", "2"))

    # Email Sending Configuration (env-only, zero hardcoded credentials or recipients)
    email_provider: str = os.environ.get("EMAIL_PROVIDER", "auto")
    email_from: str | None = os.environ.get("EMAIL_FROM")
    smtp_host: str | None = os.environ.get("SMTP_HOST")
    smtp_port: int = int(os.environ.get("SMTP_PORT", "587"))
    smtp_user: str | None = os.environ.get("SMTP_USER")
    smtp_password: str | None = os.environ.get("SMTP_PASSWORD")
    smtp_from: str | None = os.environ.get("SMTP_FROM")
    smtp_use_tls: bool = os.environ.get("SMTP_USE_TLS", "true").lower() == "true"
    smtp_use_ssl: bool = os.environ.get("SMTP_USE_SSL", "false").lower() == "true"
    sendgrid_api_key: str | None = os.environ.get("SENDGRID_API_KEY")
    resend_api_key: str | None = os.environ.get("RESEND_API_KEY")

    # GitHub SWE-Agent Configuration (env-only)
    github_token: str | None = os.environ.get("GITHUB_TOKEN")
    github_fork_owner: str | None = os.environ.get("GITHUB_FORK_OWNER")

    # Auth & Sandbox Configuration
    auth_secret: str | None = os.environ.get("AGENTIC_AUTH_SECRET")
    sandbox_root: str = os.environ.get(
        "AGENTIC_SANDBOX_ROOT", str(PROJECT_ROOT / "data" / "sandboxes")
    )

    # Placeholders for external persistence backends
    redis_url: str = os.environ.get("REDIS_URL", "redis://localhost:6379/0")
    postgres_url: str = os.environ.get("POSTGRES_URL", "postgresql://localhost:5432/agentic")
    qdrant_url: str = os.environ.get("QDRANT_URL", "http://localhost:6333")

    # Multimodal & Multi-Model RAG Configuration
    rag_embedding_provider: str = os.environ.get("RAG_EMBEDDING_PROVIDER", "auto")
    rag_embedding_model: str = os.environ.get("RAG_EMBEDDING_MODEL", "nomic-embed-text")
    rag_vision_provider: str = os.environ.get("RAG_VISION_PROVIDER", "auto")
    rag_vision_model: str = os.environ.get("RAG_VISION_MODEL", "llava")
    rag_rerank_enabled: bool = os.environ.get("RAG_RERANK_ENABLED", "0") == "1"
    rag_rerank_model: str = os.environ.get("RAG_RERANK_MODEL", "hermes3:8b")

    # MCP Server / Client Configuration
    mcp_auto_approve_categories: str = os.environ.get("MCP_AUTO_APPROVE_CATEGORIES", "")


settings = Settings()

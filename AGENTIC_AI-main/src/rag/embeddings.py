"""
Multi-Model Embedding, Hybrid Scoring, and Reranking Engine for Multimodal RAG.

Supports multiple embedding backends switchable via Settings / .env:
- local             (deterministic zero-dependency 128-dim hashed token/trigram dense vectors)
- ollama            (e.g. nomic-embed-text, mxbai-embed-large via /v1/embeddings)
- vllm              (OpenAI-compatible /embeddings)
- hermes            (HERMES_BASE_URL or Ollama /embeddings)
- openai_compatible (e.g. text-embedding-3-small via OPENAI_BASE_URL /embeddings)
- auto              (tries configured remote/local Ollama/OpenAI embeddings if available, falls back cleanly to local dense projection)
"""
from __future__ import annotations

import hashlib
import math
import os
import re
from collections import Counter
from typing import Any, Dict, List, Optional, Sequence, Tuple

import requests

from src.llm.providers import get_provider_api_key, llm_settings_store

LOCAL_EMBED_DIM = 128


def _tokenize_terms(text: str) -> List[str]:
    return re.findall(r"[a-z0-9_]+", (text or "").lower())


def local_dense_embed(text: str, dim: int = LOCAL_EMBED_DIM) -> List[float]:
    """Deterministic L2-normalized signed random-projection vector over tokens, bigrams & char trigrams."""
    vec = [0.0] * dim
    tokens = _tokenize_terms(text)
    features: List[Tuple[str, float]] = [(f"w:{tok}", 1.0) for tok in tokens]
    for i in range(len(tokens) - 1):
        features.append((f"bg:{tokens[i]}_{tokens[i + 1]}", 1.25))
    compact = re.sub(r"\s+", " ", (text or "").lower()).strip()
    if len(compact) >= 3:
        for i in range(0, min(len(compact) - 2, 1200)):
            features.append((f"tri:{compact[i : i + 3]}", 0.35))

    for feat, weight in features:
        digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
        val = int.from_bytes(digest, "little")
        idx = val % dim
        sign = 1.0 if ((val >> 8) & 1) == 0 else -1.0
        vec[idx] += sign * weight

    norm = math.sqrt(sum(v * v for v in vec))
    if norm > 0:
        vec = [round(v / norm, 6) for v in vec]
    return vec


def dense_cosine(a: Sequence[float], b: Sequence[float]) -> float:
    """Cosine similarity between two dense vectors (handles mismatched lengths cleanly by 0.0)."""
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return (dot / (na * nb)) if (na > 0 and nb > 0) else 0.0


def lexical_bm25_scores(query: str, corpus_texts: Sequence[str], k1: float = 1.5, b: float = 0.75) -> List[float]:
    """Computes normalized BM25 lexical relevance scores across corpus_texts."""
    q_terms = _tokenize_terms(query)
    if not q_terms or not corpus_texts:
        return [0.0] * len(corpus_texts)

    doc_tokens = [_tokenize_terms(t) for t in corpus_texts]
    n_docs = len(doc_tokens)
    avg_dl = sum(len(d) for d in doc_tokens) / max(n_docs, 1) or 1.0

    df: Counter[str] = Counter()
    for d in doc_tokens:
        for term in set(d):
            df[term] += 1

    raw_scores: List[float] = []
    for d in doc_tokens:
        tf = Counter(d)
        dl = len(d) or 1
        score = 0.0
        for term in q_terms:
            freq = tf.get(term, 0)
            if freq <= 0:
                continue
            idf = math.log(1.0 + (n_docs - df[term] + 0.5) / (df[term] + 0.5))
            denom = freq + k1 * (1.0 - b + b * (dl / avg_dl))
            score += idf * (freq * (k1 + 1.0) / denom)
        raw_scores.append(score)

    max_s = max(raw_scores) if raw_scores else 0.0
    if max_s <= 0:
        return [0.0] * n_docs
    return [round(s / max_s, 6) for s in raw_scores]


class MultiModelEmbedder:
    """Produces dense embeddings via configured embedding provider/model with deterministic local fallback."""

    def __init__(self, settings_store: Optional[Any] = None, timeout: float = 10.0):
        self.settings_store = settings_store or llm_settings_store
        self.timeout = timeout

    def resolve_target(
        self,
        provider_override: Optional[str] = None,
        model_override: Optional[str] = None,
    ) -> Tuple[str, str, Optional[str], Optional[str]]:
        """Returns (provider, model, base_url, api_key) based on settings & overrides."""
        cfg = self.settings_store.get()
        provider = (
            provider_override
            or os.environ.get("RAG_EMBEDDING_PROVIDER")
            or cfg.rag_embedding_provider
            or "auto"
        ).strip().lower()
        model = (
            model_override
            or os.environ.get("RAG_EMBEDDING_MODEL")
            or cfg.rag_embedding_model
            or "nomic-embed-text"
        ).strip()

        if provider == "local":
            return "local", f"local-hash-{LOCAL_EMBED_DIM}d", None, None

        if provider == "openai_compatible":
            base_url = os.environ.get("OPENAI_BASE_URL", cfg.openai_base_url)
            api_key = get_provider_api_key("openai_compatible")
            if model == "nomic-embed-text":
                model = os.environ.get("OPENAI_EMBEDDING_MODEL", "text-embedding-3-small")
            return provider, model, base_url, api_key

        if provider == "vllm":
            return provider, model, os.environ.get("VLLM_BASE_URL", cfg.vllm_base_url), None

        if provider == "hermes":
            base_url = os.environ.get("HERMES_BASE_URL", cfg.hermes_base_url) or os.environ.get(
                "OLLAMA_BASE_URL", cfg.ollama_base_url
            )
            return provider, model, base_url, get_provider_api_key("hermes")

        # "ollama" or "auto"
        if provider == "auto":
            # Prefer OpenAI embeddings if explicit OPENAI_API_KEY is present and no local Ollama override
            openai_key = get_provider_api_key("openai_compatible")
            if os.environ.get("RAG_EMBEDDING_PROVIDER") is None and openai_key and os.environ.get("OPENAI_EMBEDDING_MODEL"):
                return (
                    "openai_compatible",
                    os.environ["OPENAI_EMBEDDING_MODEL"],
                    os.environ.get("OPENAI_BASE_URL", cfg.openai_base_url),
                    openai_key,
                )
        base_url = os.environ.get("OLLAMA_BASE_URL", cfg.ollama_base_url)
        return provider, model, base_url, None

    def _call_openai_compatible_embeddings(
        self,
        texts: List[str],
        base_url: str,
        model: str,
        api_key: Optional[str],
    ) -> List[List[float]]:
        url = base_url.rstrip("/") + "/embeddings"
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        resp = requests.post(
            url,
            headers=headers,
            json={"model": model, "input": texts},
            timeout=(1.5, self.timeout),
        )
        resp.raise_for_status()
        payload = resp.json()
        items = payload.get("data") or []
        if len(items) != len(texts):
            raise RuntimeError("Embedding response length mismatch.")
        items_sorted = sorted(items, key=lambda x: x.get("index", 0))
        vectors: List[List[float]] = []
        for item in items_sorted:
            emb = item.get("embedding")
            if not isinstance(emb, list) or not emb:
                raise RuntimeError("Invalid embedding vector returned by server.")
            vectors.append([float(v) for v in emb])
        return vectors

    def embed_texts(
        self,
        texts: Sequence[str],
        provider: Optional[str] = None,
        model: Optional[str] = None,
        strict_remote: bool = False,
    ) -> Tuple[List[List[float]], Dict[str, Any]]:
        """Embeds a sequence of texts, returning (vectors, telemetry)."""
        clean_texts = [t if (t or "").strip() else " " for t in texts]
        resolved_provider, resolved_model, base_url, api_key = self.resolve_target(provider, model)

        if not clean_texts:
            return [], {"provider": resolved_provider, "model": resolved_model, "dim": 0}

        if resolved_provider != "local" and base_url:
            try:
                vectors = self._call_openai_compatible_embeddings(
                    clean_texts, base_url=base_url, model=resolved_model, api_key=api_key
                )
                return vectors, {
                    "provider": resolved_provider,
                    "model": resolved_model,
                    "dim": len(vectors[0]),
                    "fallback": False,
                }
            except Exception as exc:
                if strict_remote and resolved_provider != "auto":
                    raise RuntimeError(f"Embedding provider '{resolved_provider}' failed: {exc}") from exc
                fallback_reason = str(exc)
        else:
            fallback_reason = None

        vectors = [local_dense_embed(t) for t in clean_texts]
        return vectors, {
            "provider": "local" if resolved_provider == "local" else "local_fallback",
            "requested_provider": resolved_provider,
            "model": f"local-hash-{LOCAL_EMBED_DIM}d",
            "dim": LOCAL_EMBED_DIM,
            "fallback": resolved_provider != "local",
            **({"warning": fallback_reason} if fallback_reason else {}),
        }

"""
Local VectorStore supporting both token-frequency cosine similarity and dense
multi-model float embeddings, persisted to JSON with collection/modality filtering.
"""
from __future__ import annotations

import json
import math
import re
import threading
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

DATA_DIR = Path(__file__).resolve().parents[2] / "data"
DEFAULT_VECTOR_PATH = DATA_DIR / "vector_store.json"


def _tokenize(text: str) -> Counter:
    return Counter(re.findall(r"[a-z0-9_]+", text.lower()))


def _cosine(a: Counter, b: Counter) -> float:
    if not a or not b:
        return 0.0
    common = set(a.keys()) & set(b.keys())
    num = sum(a[k] * b[k] for k in common)
    den = math.sqrt(sum(v * v for v in a.values())) * math.sqrt(sum(v * v for v in b.values()))
    return num / den if den else 0.0


def _dense_cosine(a: Sequence[float], b: Sequence[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    num = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return (num / (na * nb)) if (na > 0 and nb > 0) else 0.0


class VectorStore:
    def __init__(
        self,
        backend: str = "local",
        store_path: Path | str = DEFAULT_VECTOR_PATH,
    ):
        self.backend = backend
        self.store_path = Path(store_path)
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._docs: List[Dict[str, Any]] = []
        self._load()

    def _load(self) -> None:
        if not self.store_path.exists():
            return
        try:
            data = json.loads(self.store_path.read_text(encoding="utf-8"))
            if isinstance(data, list):
                self._docs = data
        except Exception:
            self._docs = []

    def _save(self) -> None:
        tmp = self.store_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._docs, indent=2), encoding="utf-8")
        tmp.replace(self.store_path)

    def add(
        self,
        doc_id: str,
        text: str,
        metadata: Dict[str, Any] | None = None,
        embedding: Optional[List[float]] = None,
        embedding_model: Optional[str] = None,
    ) -> None:
        with self._lock:
            self._docs = [d for d in self._docs if d.get("id") != doc_id]
            record: Dict[str, Any] = {
                "id": doc_id,
                "text": text,
                "metadata": metadata or {},
            }
            if embedding is not None:
                record["embedding"] = embedding
            if embedding_model:
                record["embedding_model"] = embedding_model
            self._docs.append(record)
            self._save()

    def add_many(self, items: List[Dict[str, Any]]) -> None:
        with self._lock:
            ids = {it["id"] for it in items}
            self._docs = [d for d in self._docs if d.get("id") not in ids]
            self._docs.extend(items)
            self._save()

    def delete_by_doc_id(self, parent_doc_id: str) -> int:
        with self._lock:
            before = len(self._docs)
            self._docs = [
                d
                for d in self._docs
                if d.get("id") != parent_doc_id
                and (d.get("metadata") or {}).get("doc_id") != parent_doc_id
            ]
            removed = before - len(self._docs)
            if removed:
                self._save()
            return removed

    def list_entries(
        self,
        collection: Optional[str] = None,
        modality: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        with self._lock:
            out: List[Dict[str, Any]] = []
            for d in self._docs:
                meta = d.get("metadata") or {}
                if collection and meta.get("collection", "default") != collection:
                    continue
                if modality and modality != "all" and meta.get("modality") != modality:
                    continue
                out.append({k: v for k, v in d.items() if k != "embedding"})
            return out

    def query(
        self,
        query_text: str,
        top_k: int = 3,
        query_embedding: Optional[Sequence[float]] = None,
        collection: Optional[str] = None,
        modality: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        q_vec = _tokenize(query_text)
        scored: List[Tuple[float, Dict[str, Any]]] = []
        with self._lock:
            for doc in self._docs:
                meta = doc.get("metadata") or {}
                if collection and meta.get("collection", "default") != collection:
                    continue
                if modality and modality != "all" and meta.get("modality") != modality:
                    continue
                lex = _cosine(q_vec, _tokenize(doc.get("text", "")))
                emb_score = 0.0
                if query_embedding and isinstance(doc.get("embedding"), list):
                    emb_score = max(0.0, _dense_cosine(query_embedding, doc["embedding"]))
                combined = (0.6 * emb_score + 0.4 * lex) if emb_score > 0 else lex
                if combined > 0:
                    scored.append((combined, doc))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [
            {**{k: v for k, v in d.items() if k != "embedding"}, "score": round(s, 4)}
            for s, d in scored[:top_k]
        ]

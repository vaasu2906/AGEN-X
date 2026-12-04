"""
Multimodal & Multi-Model RAG Pipeline.

Orchestrates:
1. Multimodal ingestion (PDF, DOCX, PPTX, XLSX, CSV, code, markdown/text, images with VLM OCR/captioning, audio metadata).
2. Multi-model dense embedding indexing + BM25 hybrid retrieval + optional cross-model LLM reranking.
3. Grounded multimodal generation with citations and model telemetry.
"""
from __future__ import annotations

import datetime
import json
import os
import threading
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.llm.client import LLMClient, LLMUnavailableError
from src.llm.gateway import ModelGateway
from src.llm.providers import llm_settings_store
from src.memory.vector_store import VectorStore
from src.rag.embeddings import MultiModelEmbedder, dense_cosine, lexical_bm25_scores
from src.rag.extractors import (
    caption_image_with_vlm,
    chunk_sections,
    extract_multimodal,
)

DATA_DIR = Path(__file__).resolve().parents[2] / "data"
DEFAULT_RAG_DIR = DATA_DIR / "rag"


def _iso_now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


class MultimodalRAGPipeline:
    """Thread-safe multimodal knowledge base & multi-model retrieval/generation pipeline."""

    def __init__(
        self,
        rag_dir: Path | str = DEFAULT_RAG_DIR,
        embedder: Optional[MultiModelEmbedder] = None,
        gateway: Optional[ModelGateway] = None,
    ):
        self.rag_dir = Path(rag_dir)
        self.uploads_dir = self.rag_dir / "uploads"
        self.catalog_path = self.rag_dir / "catalog.json"
        self.vectors_path = self.rag_dir / "vectors.json"
        self.rag_dir.mkdir(parents=True, exist_ok=True)
        self.uploads_dir.mkdir(parents=True, exist_ok=True)

        self.embedder = embedder or MultiModelEmbedder()
        self.gateway = gateway or ModelGateway(role="planner")
        self.vector_store = VectorStore(store_path=self.vectors_path)
        self._lock = threading.Lock()
        self._catalog: Dict[str, Dict[str, Any]] = {}
        self._load_catalog()

    def _load_catalog(self) -> None:
        if not self.catalog_path.exists():
            return
        try:
            data = json.loads(self.catalog_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                self._catalog = data
        except Exception:
            self._catalog = {}

    def _save_catalog(self) -> None:
        tmp = self.catalog_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._catalog, indent=2), encoding="utf-8")
        tmp.replace(self.catalog_path)

    def ingest_bytes(
        self,
        filename: str,
        raw_bytes: bytes,
        collection: str = "default",
        modality: Optional[str] = None,
        caption: Optional[str] = None,
        caption_with_vlm: bool = True,
        metadata: Optional[Dict[str, Any]] = None,
        chunk_size: int = 850,
        chunk_overlap: int = 120,
    ) -> Dict[str, Any]:
        if not raw_bytes:
            raise ValueError("Cannot ingest empty content.")
        safe_name = Path(filename or "document.txt").name
        extraction = extract_multimodal(
            filename=safe_name,
            raw_bytes=raw_bytes,
            explicit_modality=modality,
            caption=caption,
            caption_with_vlm=caption_with_vlm,
            settings_store=self.embedder.settings_store,
        )
        chunks = chunk_sections(
            extraction.sections, chunk_size=chunk_size, chunk_overlap=chunk_overlap
        )
        if not chunks:
            raise ValueError(f"No extractable content found in '{safe_name}'.")

        doc_id = f"{extraction.doc_id}_{uuid.uuid4().hex[:4]}"
        texts = [c["text"] for c in chunks]
        vectors, emb_telemetry = self.embedder.embed_texts(texts)

        stored_items: List[Dict[str, Any]] = []
        for idx, (chunk, vec) in enumerate(zip(chunks, vectors)):
            chunk_id = f"{doc_id}#c{idx + 1}"
            meta = {
                **(metadata or {}),
                **chunk.get("metadata", {}),
                "doc_id": doc_id,
                "filename": safe_name,
                "collection": collection or "default",
                "modality": chunk["modality"],
                "section": chunk["section"],
                "chunk_index": idx + 1,
                "created_at": _iso_now(),
            }
            if extraction.image_data_url:
                meta["image_data_url"] = extraction.image_data_url
            stored_items.append(
                {
                    "id": chunk_id,
                    "text": chunk["text"],
                    "metadata": meta,
                    "embedding": vec,
                    "embedding_model": emb_telemetry.get("model"),
                }
            )

        self.vector_store.add_many(stored_items)

        doc_record: Dict[str, Any] = {
            "doc_id": doc_id,
            "filename": safe_name,
            "collection": collection or "default",
            "modality": extraction.modality,
            "chunk_count": len(stored_items),
            "created_at": _iso_now(),
            "embedding": emb_telemetry,
            "vision_model": extraction.vision_model_used,
            "preview": texts[0][:280],
            "metadata": extraction.metadata,
        }
        if extraction.image_data_url:
            doc_record["image_data_url"] = extraction.image_data_url

        with self._lock:
            self._catalog[doc_id] = doc_record
            self._save_catalog()

        return doc_record

    def ingest_text(
        self,
        text: str,
        title: str = "note.md",
        collection: str = "default",
        modality: Optional[str] = "text",
        caption: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        if not text or not text.strip():
            raise ValueError("text must not be empty.")
        return self.ingest_bytes(
            filename=title,
            raw_bytes=text.encode("utf-8"),
            collection=collection,
            modality=modality,
            caption=caption,
            caption_with_vlm=False,
            metadata=metadata,
        )

    def ingest_file(
        self,
        file_path: Path | str,
        collection: str = "default",
        modality: Optional[str] = None,
        caption: Optional[str] = None,
        caption_with_vlm: bool = True,
    ) -> Dict[str, Any]:
        p = Path(file_path)
        if not p.exists() or not p.is_file():
            raise FileNotFoundError(f"File not found: {p}")
        return self.ingest_bytes(
            filename=p.name,
            raw_bytes=p.read_bytes(),
            collection=collection,
            modality=modality,
            caption=caption,
            caption_with_vlm=caption_with_vlm,
            metadata={"source_path": str(p.resolve())},
        )

    def list_documents(
        self, collection: Optional[str] = None, modality: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        with self._lock:
            docs = list(self._catalog.values())
        if collection:
            docs = [d for d in docs if d.get("collection", "default") == collection]
        if modality and modality != "all":
            docs = [d for d in docs if d.get("modality") == modality]
        docs.sort(key=lambda d: d.get("created_at", ""), reverse=True)
        return docs

    def delete_document(self, doc_id: str) -> bool:
        removed_chunks = self.vector_store.delete_by_doc_id(doc_id)
        with self._lock:
            existed = self._catalog.pop(doc_id, None) is not None
            if existed:
                self._save_catalog()
        return existed or removed_chunks > 0

    def get_stats(self) -> Dict[str, Any]:
        cfg = self.embedder.settings_store.get()
        docs = self.list_documents()
        modalities: Dict[str, int] = {}
        total_chunks = 0
        for d in docs:
            mod = d.get("modality", "text")
            modalities[mod] = modalities.get(mod, 0) + 1
            total_chunks += int(d.get("chunk_count", 0))
        return {
            "total_documents": len(docs),
            "total_chunks": total_chunks,
            "modalities": modalities,
            "embedding_provider": cfg.rag_embedding_provider,
            "embedding_model": cfg.rag_embedding_model,
            "vision_provider": cfg.rag_vision_provider,
            "vision_model": cfg.rag_vision_model,
            "rerank_enabled": cfg.rag_rerank_enabled,
        }

    def _llm_rerank(
        self, query_text: str, candidates: List[Dict[str, Any]]
    ) -> Tuple[List[Dict[str, Any]], bool]:
        if len(candidates) <= 1:
            return candidates, False
        cfg = self.embedder.settings_store.get()
        system = (
            "You are a search relevance judge. Score each numbered chunk from 0 to 10 "
            "for how directly it answers the query. Return JSON ONLY: "
            '{"scores": [{"id": "<chunk_id>", "score": 0..10}]}'
        )
        numbered = "\n\n".join(
            f"[{c['id']}] ({c['modality']} | {c['filename']}): {c['text'][:450]}"
            for c in candidates
        )
        user = f"Query: {query_text}\n\nChunks:\n{numbered}"
        try:
            resp = self.gateway.complete(system=system, user=user, max_tokens=500, temperature=0.0)
            parsed = LLMClient.extract_json(resp.text)
            score_map = {
                str(item.get("id")): float(item.get("score", 0.0))
                for item in (parsed.get("scores") or [])
                if isinstance(item, dict)
            }
            if not score_map:
                return candidates, False
            reranked = []
            for c in candidates:
                j_score = score_map.get(c["id"], 0.0) / 10.0
                blended = round(0.55 * j_score + 0.45 * c["score"], 4)
                reranked.append({**c, "rerank_score": round(j_score, 4), "score": blended})
            reranked.sort(key=lambda x: x["score"], reverse=True)
            return reranked, True
        except Exception:
            return candidates, False

    def retrieve(
        self,
        query: str,
        top_k: int = 5,
        modality: str = "all",
        collection: Optional[str] = None,
        rerank: Optional[bool] = None,
        image_base64: Optional[str] = None,
    ) -> Dict[str, Any]:
        search_text = (query or "").strip()
        vision_query_caption: Optional[str] = None
        if image_base64:
            vision_query_caption, _ = caption_image_with_vlm(
                image_base64,
                filename="query_image.png",
                settings_store=self.embedder.settings_store,
            )
            if vision_query_caption:
                search_text = f"{search_text}\nVisual query context: {vision_query_caption}".strip()

        if not search_text:
            raise ValueError("query must not be empty.")

        with self.vector_store._lock:
            raw_docs = list(self.vector_store._docs)

        filtered: List[Dict[str, Any]] = []
        for d in raw_docs:
            meta = d.get("metadata") or {}
            if collection and meta.get("collection", "default") != collection:
                continue
            if modality and modality != "all" and meta.get("modality") != modality:
                continue
            filtered.append(d)

        if not filtered:
            return {
                "results": [],
                "embedding_telemetry": {},
                "reranked": False,
                "vision_query_caption": vision_query_caption,
            }

        q_vecs, emb_telemetry = self.embedder.embed_texts([search_text])
        q_vec = q_vecs[0] if q_vecs else []
        bm25_scores = lexical_bm25_scores(search_text, [d.get("text", "") for d in filtered])

        candidates: List[Dict[str, Any]] = []
        for doc, lex_score in zip(filtered, bm25_scores):
            meta = doc.get("metadata") or {}
            vec = doc.get("embedding")
            dense_score = max(0.0, dense_cosine(q_vec, vec)) if isinstance(vec, list) else 0.0
            if dense_score > 0 and lex_score > 0:
                score = 0.6 * dense_score + 0.4 * lex_score
            elif dense_score > 0:
                score = 0.6 * dense_score
            else:
                score = 0.5 * lex_score
            if score <= 0:
                continue
            candidates.append(
                {
                    "id": doc["id"],
                    "doc_id": meta.get("doc_id"),
                    "filename": meta.get("filename", "unknown"),
                    "modality": meta.get("modality", "text"),
                    "section": meta.get("section", "body"),
                    "collection": meta.get("collection", "default"),
                    "text": doc.get("text", ""),
                    "score": round(score, 4),
                    "dense_score": round(dense_score, 4),
                    "lexical_score": round(lex_score, 4),
                    "image_data_url": meta.get("image_data_url"),
                }
            )

        candidates.sort(key=lambda c: c["score"], reverse=True)
        cfg = self.embedder.settings_store.get()
        should_rerank = cfg.rag_rerank_enabled if rerank is None else bool(rerank)
        reranked = False
        if should_rerank and candidates:
            candidates, reranked = self._llm_rerank(search_text, candidates[: max(top_k * 2, 6)])

        return {
            "results": candidates[: max(1, int(top_k))],
            "embedding_telemetry": emb_telemetry,
            "reranked": reranked,
            "vision_query_caption": vision_query_caption,
        }

    def query(
        self,
        question: str,
        top_k: int = 5,
        modality: str = "all",
        collection: Optional[str] = None,
        generate_answer: bool = True,
        rerank: Optional[bool] = None,
        image_base64: Optional[str] = None,
    ) -> Dict[str, Any]:
        retrieval = self.retrieve(
            query=question,
            top_k=top_k,
            modality=modality,
            collection=collection,
            rerank=rerank,
            image_base64=image_base64,
        )
        results = retrieval["results"]
        citations = [
            {
                "index": i + 1,
                "doc_id": r["doc_id"],
                "filename": r["filename"],
                "modality": r["modality"],
                "section": r["section"],
                "score": r["score"],
                "excerpt": r["text"][:240],
                "image_data_url": r.get("image_data_url"),
            }
            for i, r in enumerate(results)
        ]

        if not results:
            return {
                "question": question,
                "answer": "No matching documents or multimodal assets were found in the knowledge base.",
                "citations": [],
                "results": [],
                "generation_model": "none",
                **retrieval,
            }

        generation_model = "extractive"
        answer = ""
        if generate_answer:
            context_blocks = "\n\n".join(
                f"[{i + 1}] ({r['modality']} | {r['filename']} §{r['section']}):\n{r['text']}"
                for i, r in enumerate(results)
            )
            system = (
                "You are AGEN-X Multimodal RAG Assistant. Answer ONLY using the provided retrieved context. "
                "Cite sources inline as [1], [2], etc. If the context does not contain the answer, say so clearly."
            )
            user_prompt = f"Question: {question}\n\nRetrieved Context:\n{context_blocks}"
            if retrieval.get("vision_query_caption"):
                user_prompt = f"Query Image Description: {retrieval['vision_query_caption']}\n\n{user_prompt}"
            try:
                resp = self.gateway.complete(system=system, user=user_prompt, max_tokens=900, temperature=0.1)
                answer = resp.text.strip()
                generation_model = str((resp.raw or {}).get("model") or resp.model)
            except LLMUnavailableError:
                pass

        if not answer:
            # Grounded deterministic synthesis using top retrieved multimodal passages
            lines = [f"Grounded answer from {len(results)} retrieved multimodal source(s):"]
            for i, r in enumerate(results[:3], start=1):
                snippet = " ".join(r["text"].split())[:320]
                lines.append(f"- **[{i}] {r['filename']}** (`{r['modality']}`, {r['section']}): {snippet}")
            answer = "\n".join(lines)

        return {
            "question": question,
            "answer": answer,
            "citations": citations,
            "results": results,
            "generation_model": generation_model,
            **retrieval,
        }


rag_pipeline = MultimodalRAGPipeline()

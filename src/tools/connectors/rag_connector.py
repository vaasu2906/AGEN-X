"""
Multimodal RAG Tool Connector registered in ToolRegistry as 'rag'.

Exposes ingest_text, ingest_file, search, query, list_docs, delete_doc, and stats
with workspace path safety against arbitrary host file reads.
"""
from __future__ import annotations

import base64
from pathlib import Path
from typing import Any, Dict, Optional

from src.rag.pipeline import MultimodalRAGPipeline, rag_pipeline
from src.tools.base_tool import BaseTool, ToolSchema

PROJECT_ROOT = Path(__file__).resolve().parents[3]


class RAGConnector(BaseTool):
    name = "rag"
    schema = ToolSchema(
        input_fields=[
            "operation",
            "query",
            "text",
            "title",
            "path",
            "filename",
            "content_base64",
            "modality",
            "collection",
            "top_k",
            "doc_id",
            "caption",
            "rerank",
        ],
        output_fields=[
            "status",
            "answer",
            "results",
            "citations",
            "doc_id",
            "documents",
            "stats",
            "confirmation",
        ],
    )

    def __init__(
        self,
        pipeline: Optional[MultimodalRAGPipeline] = None,
        allowed_roots: Optional[list[Path]] = None,
    ):
        self.pipeline = pipeline or rag_pipeline
        self.allowed_roots = [
            p.resolve()
            for p in (
                allowed_roots
                or [
                    PROJECT_ROOT / "data",
                    PROJECT_ROOT / "examples",
                    PROJECT_ROOT / "README.md",
                ]
            )
        ]

    def _validate_safe_path(self, raw_path: str) -> Path:
        p = Path(raw_path)
        if not p.is_absolute():
            p = (PROJECT_ROOT / p).resolve()
        else:
            p = p.resolve()

        # Block sensitive config/secret paths
        low = str(p).lower()
        if any(tok in low for tok in ("\\.env", "/.env", "\\.git\\", "/.git/")):
            raise PermissionError(f"Access to sensitive path blocked: {raw_path}")

        for root in self.allowed_roots:
            if p == root or root in p.parents:
                return p
        raise PermissionError(
            f"Path '{raw_path}' is outside allowed RAG ingestion roots ({[str(r) for r in self.allowed_roots]})."
        )

    def run(self, args: Dict[str, Any]) -> Dict[str, Any]:
        op = str(args.get("operation") or ("query" if args.get("query") else "stats")).strip().lower()
        collection = str(args.get("collection") or "default").strip()

        if op in ("stats", "status"):
            stats = self.pipeline.get_stats()
            return {"status": "ok", "stats": stats, "confirmation": "RAG stats retrieved."}

        if op in ("list", "list_docs", "documents"):
            docs = self.pipeline.list_documents(
                collection=args.get("collection"),
                modality=args.get("modality"),
            )
            return {
                "status": "ok",
                "documents": docs,
                "confirmation": f"Listed {len(docs)} RAG document(s).",
            }

        if op == "delete_doc":
            doc_id = str(args.get("doc_id") or "").strip()
            if not doc_id:
                raise ValueError("'doc_id' is required for delete_doc.")
            deleted = self.pipeline.delete_document(doc_id)
            return {
                "status": "deleted" if deleted else "not_found",
                "doc_id": doc_id,
                "confirmation": f"Document '{doc_id}' {'removed' if deleted else 'not found'}.",
            }

        if op == "ingest_text":
            text = str(args.get("text") or "")
            title = str(args.get("title") or args.get("filename") or "note.md")
            doc = self.pipeline.ingest_text(
                text=text,
                title=title,
                collection=collection,
                modality=args.get("modality") or "text",
                caption=args.get("caption"),
            )
            return {
                "status": "ingested",
                "doc_id": doc["doc_id"],
                "documents": [doc],
                "confirmation": f"Ingested '{doc['filename']}' ({doc['chunk_count']} chunk(s)).",
            }

        if op == "ingest_bytes":
            filename = str(args.get("filename") or args.get("title") or "upload.bin")
            b64 = str(args.get("content_base64") or "")
            if "," in b64 and b64.startswith("data:"):
                b64 = b64.split(",", 1)[1]
            raw = base64.b64decode(b64)
            doc = self.pipeline.ingest_bytes(
                filename=filename,
                raw_bytes=raw,
                collection=collection,
                modality=args.get("modality"),
                caption=args.get("caption"),
            )
            return {
                "status": "ingested",
                "doc_id": doc["doc_id"],
                "documents": [doc],
                "confirmation": f"Ingested '{doc['filename']}' ({doc['modality']}, {doc['chunk_count']} chunk(s)).",
            }

        if op == "ingest_file":
            raw_path = str(args.get("path") or "").strip()
            if not raw_path:
                raise ValueError("'path' is required for ingest_file.")
            safe_path = self._validate_safe_path(raw_path)
            doc = self.pipeline.ingest_file(
                safe_path,
                collection=collection,
                modality=args.get("modality"),
                caption=args.get("caption"),
            )
            return {
                "status": "ingested",
                "doc_id": doc["doc_id"],
                "documents": [doc],
                "confirmation": f"Ingested '{doc['filename']}' ({doc['modality']}, {doc['chunk_count']} chunk(s)).",
            }

        if op == "search":
            query = str(args.get("query") or "")
            top_k = int(args.get("top_k") or 5)
            res = self.pipeline.retrieve(
                query=query,
                top_k=top_k,
                modality=str(args.get("modality") or "all"),
                collection=args.get("collection"),
                rerank=args.get("rerank"),
            )
            return {
                "status": "ok",
                "results": res["results"],
                "confirmation": f"Retrieved {len(res['results'])} multimodal chunk(s).",
            }

        if op == "query":
            query = str(args.get("query") or "")
            top_k = int(args.get("top_k") or 5)
            res = self.pipeline.query(
                question=query,
                top_k=top_k,
                modality=str(args.get("modality") or "all"),
                collection=args.get("collection"),
                rerank=args.get("rerank"),
            )
            return {
                "status": "ok",
                "answer": res["answer"],
                "results": res["results"],
                "citations": res["citations"],
                "confirmation": f"Answered query using {len(res['results'])} retrieved chunk(s).",
            }

        raise ValueError(f"Unsupported rag operation: '{op}'")

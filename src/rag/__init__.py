"""Multimodal & Multi-Model Retrieval-Augmented Generation (RAG) subsystem."""
from __future__ import annotations

from src.rag.embeddings import MultiModelEmbedder, dense_cosine, lexical_bm25_scores
from src.rag.extractors import ExtractedSection, ExtractionResult, chunk_sections, extract_multimodal
from src.rag.pipeline import MultimodalRAGPipeline, rag_pipeline

__all__ = [
    "ExtractedSection",
    "ExtractionResult",
    "MultiModelEmbedder",
    "MultimodalRAGPipeline",
    "chunk_sections",
    "dense_cosine",
    "extract_multimodal",
    "lexical_bm25_scores",
    "rag_pipeline",
]

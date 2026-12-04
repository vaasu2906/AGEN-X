"""Tests for Multimodal & Multi-Model RAG (PDF, DOCX, XLSX, Images, Vision, Embeddings, Rerank, API)."""
from __future__ import annotations

import base64
import io
import json
import struct
import zipfile
import zlib
from unittest.mock import Mock, patch

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook

from src.agents.autonomous import AutonomousAgentEngine
from src.api.main import app
from src.llm.gateway import ModelGateway
from src.llm.providers import LLMSettingsStore
from src.memory.vector_store import VectorStore
from src.rag.embeddings import MultiModelEmbedder
from src.rag.pipeline import MultimodalRAGPipeline
from src.tools.connectors.rag_connector import RAGConnector


def _make_minimal_png(width: int = 32, height: int = 16) -> bytes:
    """Builds a minimal valid PNG image header + IDAT + IEND chunk without Pillow."""
    def _chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    raw_scanline = b"\x00" + (b"\xff\x00\x00" * width)
    idat = zlib.compress(raw_scanline * height)
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")


def _make_minimal_docx(paragraph: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            f"<w:body><w:p><w:r><w:t>{paragraph}</w:t></w:r></w:p></w:body></w:document>"
        )
        zf.writestr("word/document.xml", xml)
    return buf.getvalue()


def _make_minimal_xlsx() -> bytes:
    buf = io.BytesIO()
    wb = Workbook()
    ws = wb.active
    ws.title = "Metrics"
    ws.append(["Region", "Revenue"])
    ws.append(["APAC", 94000])
    wb.save(buf)
    return buf.getvalue()


def _make_minimal_pdf(text: str) -> bytes:
    return (
        b"%PDF-1.4\n1 0 obj << /Type /Catalog >> endobj\n"
        b"2 0 obj << /Length 64 >>\nstream\n"
        + f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode("latin-1")
        + b"\nendstream\nendobj\n%%EOF"
    )


class TestMultimodalExtractorsAndPipeline:
    def test_legacy_vector_store_backward_compatibility(self, tmp_path):
        vs = VectorStore(store_path=tmp_path / "vs.json")
        vs.add("d1", "FastAPI authentication middleware with HMAC cookies", {"tag": "web"})
        hits = vs.query("HMAC cookies authentication", top_k=2)
        assert len(hits) == 1
        assert hits[0]["id"] == "d1"
        assert hits[0]["score"] > 0

    def test_ingests_pdf_docx_xlsx_code_and_image_with_modality_filtering(self, tmp_path):
        settings = LLMSettingsStore(store_path=tmp_path / "llm.json")
        settings.update({"rag_embedding_provider": "local", "rag_vision_provider": "disabled"})
        rag = MultimodalRAGPipeline(
            rag_dir=tmp_path / "rag",
            embedder=MultiModelEmbedder(settings_store=settings),
            gateway=ModelGateway(role="planner", backend_priority=["ollama"], settings_store=settings),
        )

        # Ingest PDF, DOCX, XLSX, Python code, and PNG image
        pdf_doc = rag.ingest_bytes("q3_report.pdf", _make_minimal_pdf("Q3 Cloud Spend reached 42000 dollars"))
        docx_doc = rag.ingest_bytes("architecture.docx", _make_minimal_docx("Zero-trust sandbox enforces path safety."))
        xlsx_doc = rag.ingest_bytes("revenue.xlsx", _make_minimal_xlsx())
        code_doc = rag.ingest_text("def verify_hmac_signature(token):\n    return True\n", title="auth.py", modality="code")
        img_doc = rag.ingest_bytes(
            "diagram.png",
            _make_minimal_png(64, 32),
            caption="System architecture diagram showing MCP Server connected to Hermes 3",
            caption_with_vlm=False,
        )

        assert pdf_doc["modality"] == "document"
        assert docx_doc["modality"] == "document"
        assert xlsx_doc["modality"] == "table"
        assert code_doc["modality"] == "code"
        assert img_doc["modality"] == "image"
        assert img_doc["metadata"]["width"] == 64
        assert img_doc["metadata"]["height"] == 32
        assert img_doc["image_data_url"].startswith("data:image/png;base64,")

        # Filter specifically by image modality
        img_res = rag.query("architecture diagram Hermes 3", modality="image", generate_answer=False)
        assert len(img_res["results"]) >= 1
        assert all(r["modality"] == "image" for r in img_res["results"])

        # Filter by table modality
        tbl_res = rag.query("APAC Revenue 94000", modality="table", generate_answer=False)
        assert any("94000" in r["text"] for r in tbl_res["results"])

        # Filter by code modality
        code_res = rag.query("verify_hmac_signature", modality="code", generate_answer=False)
        assert any("verify_hmac_signature" in r["text"] for r in code_res["results"])

        # Delete document & confirm stats
        assert rag.delete_document(pdf_doc["doc_id"]) is True
        stats = rag.get_stats()
        assert stats["total_documents"] == 4

    def test_vision_model_captions_image_on_ingest_and_multi_model_embeddings(self, tmp_path):
        settings = LLMSettingsStore(store_path=tmp_path / "llm.json")
        settings.update(
            {
                "rag_embedding_provider": "openai_compatible",
                "rag_embedding_model": "text-embedding-3-small",
                "rag_vision_provider": "openai_compatible",
                "rag_vision_model": "gpt-4o-mini",
            }
        )
        rag = MultimodalRAGPipeline(
            rag_dir=tmp_path / "rag",
            embedder=MultiModelEmbedder(settings_store=settings),
            gateway=ModelGateway(role="planner", settings_store=settings),
        )

        def fake_post(url, *args, **kwargs):
            resp = Mock()
            resp.raise_for_status = Mock()
            if url.endswith("/chat/completions"):
                resp.json.return_value = {
                    "choices": [{"message": {"content": "Flowchart of Multimodal RAG with Qdrant vector DB."}}]
                }
            elif url.endswith("/embeddings"):
                inputs = kwargs["json"]["input"]
                resp.json.return_value = {
                    "data": [{"index": i, "embedding": [0.25, 0.5, 0.75, 0.1]} for i in range(len(inputs))]
                }
            else:
                raise AssertionError(f"Unexpected URL: {url}")
            return resp

        with patch("src.rag.extractors.requests.post", side_effect=fake_post), patch(
            "src.rag.embeddings.requests.post", side_effect=fake_post
        ):
            doc = rag.ingest_bytes("flowchart.png", _make_minimal_png(20, 20), caption_with_vlm=True)
            assert doc["vision_model"] == "openai_compatible:gpt-4o-mini"
            assert "Flowchart of Multimodal RAG" in doc["preview"]
            assert doc["embedding"]["provider"] == "openai_compatible"
            assert doc["embedding"]["dim"] == 4

            search = rag.retrieve("Qdrant vector flowchart")
            assert search["results"][0]["doc_id"] == doc["doc_id"]
            assert search["embedding_telemetry"]["provider"] == "openai_compatible"

    def test_rag_connector_enforces_safe_paths(self, tmp_path):
        rag = MultimodalRAGPipeline(rag_dir=tmp_path / "rag")
        conn = RAGConnector(pipeline=rag, allowed_roots=[tmp_path / "allowed"])
        with pytest.raises(PermissionError):
            conn.run({"operation": "ingest_file", "path": ".env"})

    def test_rag_api_endpoints_and_autonomous_agent_integration(self, tmp_path, monkeypatch):
        from src.api import routes

        settings = LLMSettingsStore(store_path=tmp_path / "llm.json")
        settings.update({"rag_embedding_provider": "local", "rag_vision_provider": "disabled"})
        rag = MultimodalRAGPipeline(
            rag_dir=tmp_path / "rag",
            embedder=MultiModelEmbedder(settings_store=settings),
            gateway=ModelGateway(role="planner", backend_priority=["ollama"], settings_store=settings),
        )
        monkeypatch.setattr(routes, "rag_pipeline", rag)
        client = TestClient(app)

        # Ingest image via base64 JSON API
        b64_img = base64.b64encode(_make_minimal_png(48, 24)).decode("ascii")
        res_ing = client.post(
            "/api/rag/ingest",
            json={
                "filename": "server_topology.png",
                "content_base64": f"data:image/png;base64,{b64_img}",
                "caption": "MCP HTTP Server listens on /mcp and connects to Hermes 3",
                "caption_with_vlm": False,
            },
        )
        assert res_ing.status_code == 200
        doc_id = res_ing.json()["document"]["doc_id"]

        res_q = client.post(
            "/api/rag/query",
            json={"question": "Where does MCP HTTP Server listen?", "modality": "image"},
        )
        assert res_q.status_code == 200
        assert "/mcp" in res_q.json()["answer"]
        assert len(res_q.json()["citations"]) == 1

        # Verify AutonomousAgentEngine queries RAG cleanly via 'rag' tool
        auto = AutonomousAgentEngine(
            store_path=tmp_path / "sessions.json",
            sandbox_root=tmp_path / "sandboxes",
            gateway=ModelGateway(role="planner", backend_priority=["ollama"], settings_store=settings),
        )
        auto.registry._tools["rag"] = RAGConnector(pipeline=rag)
        with patch("requests.post", side_effect=ConnectionError("offline")):
            sess = auto.run_message(None, "Search knowledge base for MCP HTTP Server", background=False)
        assert sess.status == "completed"
        assert any(tc["tool"] == "rag" for tc in sess.tool_calls)
        assert "/mcp" in sess.messages[-1]["content"]

        # Delete via API
        del_res = client.delete(f"/api/rag/documents/{doc_id}")
        assert del_res.status_code == 200

    def test_cross_model_reranking_and_image_query_retrieval(self, tmp_path, monkeypatch):
        monkeypatch.setenv("OPENAI_API_KEY", "test-openai-key")
        settings = LLMSettingsStore(store_path=tmp_path / "llm.json")
        settings.update(
            {
                "rag_embedding_provider": "local",
                "rag_vision_provider": "openai_compatible",
                "rag_vision_model": "gpt-4o-mini",
            }
        )
        gw = ModelGateway(role="planner", provider="openai_compatible", settings_store=settings)
        rag = MultimodalRAGPipeline(
            rag_dir=tmp_path / "rag",
            embedder=MultiModelEmbedder(settings_store=settings),
            gateway=gw,
        )
        d1 = rag.ingest_text("MCP stdio subprocess protocol handles tools/list.", title="mcp.md")
        d2 = rag.ingest_text("REST HTTP protocol handles webhooks and healthchecks.", title="http.md")

        def fake_post(url, *args, **kwargs):
            resp = Mock()
            resp.raise_for_status = Mock()
            body = kwargs.get("json") or {}
            msgs = body.get("messages") or []
            sys_txt = str(msgs[0].get("content") or "") if msgs else ""
            if isinstance(msgs[-1].get("content"), list):
                txt = "Screenshot showing MCP tools/list JSON-RPC handshake"
            elif "relevance judge" in sys_txt:
                txt = json.dumps(
                    {
                        "scores": [
                            {"id": f"{d1['doc_id']}#c1", "score": 9.8},
                            {"id": f"{d2['doc_id']}#c1", "score": 1.0},
                        ]
                    }
                )
            else:
                txt = "MCP uses JSON-RPC tools/list [1]."
            resp.json.return_value = {"choices": [{"message": {"content": txt}}]}
            return resp

        b64_query = "data:image/png;base64," + base64.b64encode(_make_minimal_png(10, 10)).decode("ascii")
        with patch("src.rag.extractors.requests.post", side_effect=fake_post), patch(
            "src.llm.providers.requests.post", side_effect=fake_post
        ):
            ans = rag.query(
                "How does this screenshot protocol list tools?",
                rerank=True,
                image_base64=b64_query,
            )
        assert ans["reranked"] is True
        assert "MCP" in (ans.get("vision_query_caption") or "")
        assert ans["results"][0]["doc_id"] == d1["doc_id"]
        assert "[1]" in ans["answer"]

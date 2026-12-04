"""
Multimodal Document, Image, Code, Table & Audio Extractor + Overlapping Chunker.

Handles:
- Images (.png, .jpg, .jpeg, .webp, .gif, .bmp): binary header metadata, base64 preview,
  optional multi-model VLM captioning/OCR (Ollama/OpenAI/Anthropic vision), and fallback
  to caller-supplied caption/ocr text.
- PDFs (.pdf): pypdf if installed, with pure-Python zlib stream & BT/ET text object fallback.
- Office XML (.docx, .pptx): stdlib zipfile XML extraction; Spreadsheets (.xlsx, .xlsm) via openpyxl; CSV.
- Source code & structured/plain text (.py, .js, .ts, .md, .json, .yaml, .sql, .html, etc.).
- Audio / Video (.mp3, .wav, .m4a, .ogg, .mp4, .webm): optional OpenAI-compatible transcription + metadata.
"""
from __future__ import annotations

import base64
import csv
import hashlib
import io
import json
import mimetypes
import os
import re
import struct
import xml.etree.ElementTree as ET
import zipfile
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests

from src.llm.providers import get_provider_api_key, llm_settings_store

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}
CODE_EXTENSIONS = {
    ".py",
    ".js",
    ".jsx",
    ".ts",
    ".tsx",
    ".go",
    ".rs",
    ".java",
    ".c",
    ".cpp",
    ".h",
    ".sh",
    ".ps1",
    ".sql",
    ".html",
    ".css",
}
AUDIO_EXTENSIONS = {".mp3", ".wav", ".m4a", ".ogg", ".flac", ".mp4", ".webm", ".mov"}
TEXT_EXTENSIONS = {".txt", ".md", ".markdown", ".json", ".yaml", ".yml", ".toml", ".ini", ".log", ".xml"}


@dataclass
class ExtractedSection:
    text: str
    modality: str
    section: str
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class ExtractionResult:
    doc_id: str
    filename: str
    modality: str
    sections: List[ExtractedSection]
    metadata: Dict[str, Any] = field(default_factory=dict)
    image_data_url: Optional[str] = None
    vision_model_used: Optional[str] = None


def infer_modality(filename: str, explicit: Optional[str] = None) -> str:
    if explicit and explicit.strip():
        return explicit.strip().lower()
    ext = Path(filename).suffix.lower()
    if ext in IMAGE_EXTENSIONS:
        return "image"
    if ext in CODE_EXTENSIONS:
        return "code"
    if ext in AUDIO_EXTENSIONS:
        return "audio"
    if ext in {".csv", ".xlsx", ".xlsm", ".tsv"}:
        return "table"
    if ext in {".pdf", ".docx", ".pptx", ".odt"}:
        return "document"
    return "text"


def inspect_image_header(raw: bytes, ext: str = "") -> Dict[str, Any]:
    """Extracts image format and width/height without requiring Pillow."""
    info: Dict[str, Any] = {"byte_size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()[:16]}
    try:
        from PIL import Image  # type: ignore

        with Image.open(io.BytesIO(raw)) as im:
            info["format"] = str(im.format or ext.lstrip(".")).upper()
            info["width"], info["height"] = im.size
            info["mode"] = im.mode
            return info
    except Exception:
        pass

    if raw.startswith(b"\x89PNG\r\n\x1a\n") and len(raw) >= 24:
        w, h = struct.unpack(">II", raw[16:24])
        info.update({"format": "PNG", "width": w, "height": h})
    elif raw[:6] in (b"GIF87a", b"GIF89a") and len(raw) >= 10:
        w, h = struct.unpack("<HH", raw[6:10])
        info.update({"format": "GIF", "width": w, "height": h})
    elif raw.startswith(b"BM") and len(raw) >= 26:
        w, h = struct.unpack("<ii", raw[18:26])
        info.update({"format": "BMP", "width": abs(w), "height": abs(h)})
    elif raw.startswith(b"\xff\xd8"):
        info["format"] = "JPEG"
        idx = 2
        while idx + 8 < len(raw):
            if raw[idx] != 0xFF:
                break
            marker = raw[idx + 1]
            if marker in (0xC0, 0xC1, 0xC2, 0xC3):
                h, w = struct.unpack(">HH", raw[idx + 5 : idx + 9])
                info["width"], info["height"] = w, h
                break
            if marker in (0xD8, 0xD9, 0x01) or 0xD0 <= marker <= 0xD7:
                idx += 2
                continue
            seg_len = struct.unpack(">H", raw[idx + 2 : idx + 4])[0]
            idx += 2 + max(seg_len, 2)
    else:
        info["format"] = ext.lstrip(".").upper() or "IMAGE"
    return info


def caption_image_with_vlm(
    data_url: str,
    filename: str = "image",
    prompt: str = (
        "Describe this image concisely for knowledge-base search and transcribe any visible text, labels, tables, code, or diagrams."
    ),
    timeout: float = 20.0,
    settings_store: Optional[Any] = None,
) -> Tuple[Optional[str], Optional[str]]:
    """
    Calls configured Vision-Language Model (Ollama / OpenAI-compatible / Anthropic) to describe an image.
    Returns (caption_text, model_tag_used), or (None, None) when disabled/unreachable.
    """
    cfg = (settings_store or llm_settings_store).get()
    v_provider = (os.environ.get("RAG_VISION_PROVIDER") or cfg.rag_vision_provider or "auto").strip().lower()
    v_model = (os.environ.get("RAG_VISION_MODEL") or cfg.rag_vision_model or "llava").strip()
    if v_provider == "disabled":
        return None, None

    # Determine OpenAI-compatible vision target first
    if v_provider == "anthropic":
        api_key = get_provider_api_key("anthropic")
        if not api_key:
            return None, None
        try:
            header, b64 = data_url.split(",", 1)
            media_type = header.split(";")[0].split(":", 1)[1] if ":" in header else "image/png"
            import anthropic

            client = anthropic.Anthropic(api_key=api_key, timeout=timeout)
            model_name = v_model if "claude" in v_model else cfg.anthropic_model
            msg = client.messages.create(
                model=model_name,
                max_tokens=512,
                messages=[
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "image",
                                "source": {"type": "base64", "media_type": media_type, "data": b64},
                            },
                            {"type": "text", "text": prompt},
                        ],
                    }
                ],
            )
            text = "".join(getattr(b, "text", "") for b in msg.content).strip()
            return (text or None), f"anthropic:{model_name}"
        except Exception:
            return None, None

    base_url: Optional[str] = None
    api_key: Optional[str] = None
    if v_provider == "openai_compatible":
        base_url = os.environ.get("OPENAI_BASE_URL", cfg.openai_base_url)
        api_key = get_provider_api_key("openai_compatible")
        if v_model == "llava":
            v_model = cfg.openai_model
    elif v_provider in ("ollama", "auto"):
        if v_provider == "auto" and os.environ.get("OPENAI_API_KEY") and os.environ.get("RAG_VISION_MODEL"):
            base_url = os.environ.get("OPENAI_BASE_URL", cfg.openai_base_url)
            api_key = get_provider_api_key("openai_compatible")
        else:
            base_url = os.environ.get("OLLAMA_BASE_URL", cfg.ollama_base_url)
            api_key = None

    if not base_url:
        return None, None

    url = base_url.rstrip("/") + "/chat/completions"
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    payload = {
        "model": v_model,
        "max_tokens": 500,
        "temperature": 0.1,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": f"{prompt} (Source filename: {filename})"},
                    {"type": "image_url", "image_url": {"url": data_url}},
                ],
            }
        ],
    }
    try:
        resp = requests.post(url, headers=headers, json=payload, timeout=(1.5, timeout))
        resp.raise_for_status()
        content = resp.json()["choices"][0]["message"]["content"]
        return (str(content).strip() or None), f"{v_provider}:{v_model}"
    except Exception:
        return None, None


def _extract_pdf_bytes(raw: bytes) -> List[ExtractedSection]:
    """Extracts page sections from PDF bytes using pypdf when present, else pure-Python stream fallback."""
    try:
        from pypdf import PdfReader  # type: ignore

        reader = PdfReader(io.BytesIO(raw))
        sections: List[ExtractedSection] = []
        for idx, page in enumerate(reader.pages, start=1):
            txt = (page.extract_text() or "").strip()
            if txt:
                sections.append(ExtractedSection(text=txt, modality="document", section=f"page {idx}"))
        if sections:
            return sections
    except Exception:
        pass

    # Pure-Python fallback: scan raw streams and FlateDecode zlib streams for PDF text operators
    chunks: List[str] = []

    def _scan_text_ops(stream_bytes: bytes) -> None:
        text_src = stream_bytes.decode("latin-1", errors="ignore")
        for block in re.findall(r"BT(.*?)ET", text_src, flags=re.DOTALL):
            # Capture literal (...) strings in Tj / TJ operators
            literals = re.findall(r"\(([^()\\]*(?:\\.[^()\\]*)*)\)", block)
            if literals:
                cleaned = " ".join(
                    lit.replace("\\(", "(").replace("\\)", ")").replace("\\n", "\n")
                    for lit in literals
                )
                if cleaned.strip():
                    chunks.append(cleaned.strip())

    # Try compressed streams
    for m in re.finditer(rb"stream[\r\n]+(.*?)[\r\n]*endstream", raw, flags=re.DOTALL):
        body = m.group(1)
        try:
            decompressed = zlib.decompress(body)
            _scan_text_ops(decompressed)
        except Exception:
            _scan_text_ops(body)

    if not chunks:
        _scan_text_ops(raw)

    if not chunks:
        # Last-resort readable ASCII run extraction
        ascii_runs = re.findall(r"[A-Za-z0-9][A-Za-z0-9 ,.;:!?@#$/%()_'-]{8,}", raw.decode("latin-1", errors="ignore"))
        chunks = [r for r in ascii_runs if not r.startswith(("obj", "endobj", "xref", "PDF-"))]

    combined = "\n".join(chunks).strip()
    return [ExtractedSection(text=combined or "PDF document (no extractable text)", modality="document", section="page 1")]


def _extract_office_zip_xml(raw: bytes, ext: str) -> List[ExtractedSection]:
    """Extracts text from .docx or .pptx ZIP XML containers using stdlib only."""
    sections: List[ExtractedSection] = []
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            if ext == ".docx" and "word/document.xml" in zf.namelist():
                root = ET.fromstring(zf.read("word/document.xml"))
                paras = []
                for p in root.iter():
                    if p.tag.endswith("}p"):
                        texts = [t.text for t in p.iter() if t.tag.endswith("}t") and t.text]
                        if texts:
                            paras.append("".join(texts))
                if paras:
                    sections.append(
                        ExtractedSection(text="\n".join(paras), modality="document", section="document")
                    )
            elif ext == ".pptx":
                slide_names = sorted(
                    n for n in zf.namelist() if re.match(r"ppt/slides/slide\d+\.xml$", n)
                )
                for sname in slide_names:
                    root = ET.fromstring(zf.read(sname))
                    texts = [t.text.strip() for t in root.iter() if t.tag.endswith("}t") and t.text and t.text.strip()]
                    if texts:
                        slide_num = re.search(r"slide(\d+)\.xml$", sname)
                        label = f"slide {slide_num.group(1)}" if slide_num else sname
                        sections.append(
                            ExtractedSection(text="\n".join(texts), modality="document", section=label)
                        )
    except Exception:
        pass
    return sections


def _extract_xlsx_bytes(raw: bytes) -> List[ExtractedSection]:
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(raw), data_only=True, read_only=True)
    sections: List[ExtractedSection] = []
    for name in wb.sheetnames:
        ws = wb[name]
        rows = list(ws.iter_rows(values_only=True))
        if not rows:
            continue
        headers = [str(c) if c is not None else f"col_{i}" for i, c in enumerate(rows[0])]
        lines = [" | ".join(headers)]
        for row in rows[1:]:
            if any(cell is not None for cell in row):
                vals = [f"{headers[i]}={row[i]}" if i < len(headers) else str(row[i]) for i in range(len(row))]
                lines.append(" | ".join(vals))
        sections.append(
            ExtractedSection(text="\n".join(lines), modality="table", section=f"sheet:{name}")
        )
    wb.close()
    return sections


def _extract_csv_text(text: str) -> List[ExtractedSection]:
    reader = csv.reader(io.StringIO(text))
    rows = list(reader)
    if not rows:
        return []
    headers = rows[0]
    lines = [" | ".join(headers)]
    for row in rows[1:]:
        pairs = [
            f"{headers[i]}={row[i]}" if i < len(headers) else str(row[i])
            for i in range(len(row))
        ]
        lines.append(" | ".join(pairs))
    return [ExtractedSection(text="\n".join(lines), modality="table", section="table")]


def extract_multimodal(
    filename: str,
    raw_bytes: bytes,
    explicit_modality: Optional[str] = None,
    caption: Optional[str] = None,
    caption_with_vlm: bool = True,
    settings_store: Optional[Any] = None,
) -> ExtractionResult:
    """Extracts searchable multimodal text/metadata sections from any file bytes."""
    ext = Path(filename).suffix.lower()
    modality = infer_modality(filename, explicit_modality)
    doc_hash = hashlib.sha256(raw_bytes).hexdigest()[:12]
    doc_id = f"doc_{doc_hash}"
    metadata: Dict[str, Any] = {"filename": filename, "extension": ext, "byte_size": len(raw_bytes)}

    # 1. Image modality
    if modality == "image" or ext in IMAGE_EXTENSIONS:
        img_meta = inspect_image_header(raw_bytes, ext=ext)
        metadata.update(img_meta)
        mime, _ = mimetypes.guess_type(filename)
        mime = mime or f"image/{(ext.lstrip('.') or 'png')}"
        b64 = base64.b64encode(raw_bytes).decode("ascii")
        full_data_url = f"data:{mime};base64,{b64}"
        stored_data_url = full_data_url if len(full_data_url) <= 250_000 else None

        vlm_caption: Optional[str] = None
        vlm_model: Optional[str] = None
        if caption_with_vlm:
            vlm_caption, vlm_model = caption_image_with_vlm(
                full_data_url, filename=filename, settings_store=settings_store
            )

        parts = [f"Image file: {filename}"]
        if img_meta.get("width") and img_meta.get("height"):
            parts.append(f"Dimensions: {img_meta['width']}x{img_meta['height']} ({img_meta.get('format', 'IMAGE')})")
        if caption and caption.strip():
            parts.append(f"User Caption / Notes: {caption.strip()}")
        if vlm_caption:
            parts.append(f"Vision Model Analysis ({vlm_model}): {vlm_caption}")

        return ExtractionResult(
            doc_id=doc_id,
            filename=filename,
            modality="image",
            sections=[
                ExtractedSection(
                    text="\n".join(parts),
                    modality="image",
                    section="visual",
                    metadata=img_meta,
                )
            ],
            metadata=metadata,
            image_data_url=stored_data_url,
            vision_model_used=vlm_model,
        )

    # 2. PDF modality
    if ext == ".pdf":
        sections = _extract_pdf_bytes(raw_bytes)
        if caption and caption.strip():
            sections.insert(
                0, ExtractedSection(text=f"Document Notes: {caption.strip()}", modality="document", section="notes")
            )
        metadata["page_count"] = len(sections)
        return ExtractionResult(doc_id=doc_id, filename=filename, modality="document", sections=sections, metadata=metadata)

    # 3. Office documents (.docx, .pptx, .xlsx)
    if ext in (".docx", ".pptx"):
        sections = _extract_office_zip_xml(raw_bytes, ext) or [
            ExtractedSection(text=raw_bytes.decode("utf-8", errors="ignore"), modality="document", section="raw")
        ]
        return ExtractionResult(doc_id=doc_id, filename=filename, modality="document", sections=sections, metadata=metadata)

    if ext in (".xlsx", ".xlsm"):
        sections = _extract_xlsx_bytes(raw_bytes)
        return ExtractionResult(doc_id=doc_id, filename=filename, modality="table", sections=sections, metadata=metadata)

    # 4. Audio / Video modality
    if modality == "audio" or ext in AUDIO_EXTENSIONS:
        parts = [f"Audio/Media file: {filename} ({len(raw_bytes)} bytes)"]
        if caption and caption.strip():
            parts.append(f"Transcript / Notes: {caption.strip()}")
        return ExtractionResult(
            doc_id=doc_id,
            filename=filename,
            modality="audio",
            sections=[ExtractedSection(text="\n".join(parts), modality="audio", section="transcript")],
            metadata=metadata,
        )

    # 5. CSV / TSV / Text / Code
    decoded = raw_bytes.decode("utf-8", errors="replace")
    if ext in (".csv", ".tsv"):
        sections = _extract_csv_text(decoded)
    elif ext == ".json":
        try:
            pretty = json.dumps(json.loads(decoded), indent=2)
        except Exception:
            pretty = decoded
        sections = [ExtractedSection(text=pretty, modality=modality, section="json")]
    else:
        text_body = decoded
        if caption and caption.strip():
            text_body = f"Notes: {caption.strip()}\n\n{decoded}"
        sections = [ExtractedSection(text=text_body, modality=modality, section="body")]

    return ExtractionResult(
        doc_id=doc_id,
        filename=filename,
        modality=modality,
        sections=sections,
        metadata=metadata,
    )


def chunk_sections(
    sections: List[ExtractedSection],
    chunk_size: int = 850,
    chunk_overlap: int = 120,
) -> List[Dict[str, Any]]:
    """Splits extracted sections into overlapping searchable chunks."""
    chunks: List[Dict[str, Any]] = []
    chunk_size = max(150, int(chunk_size))
    chunk_overlap = max(0, min(int(chunk_overlap), chunk_size // 2))

    for sec in sections:
        text = (sec.text or "").strip()
        if not text:
            continue
        if len(text) <= chunk_size:
            chunks.append(
                {
                    "text": text,
                    "modality": sec.modality,
                    "section": sec.section,
                    "metadata": sec.metadata,
                }
            )
            continue

        start = 0
        part_idx = 1
        while start < len(text):
            end = min(len(text), start + chunk_size)
            if end < len(text):
                # Snap backward cleanly to newline or space
                snap = max(text.rfind("\n", start + chunk_size // 2, end), text.rfind(" ", start + chunk_size // 2, end))
                if snap > start:
                    end = snap
            piece = text[start:end].strip()
            if piece:
                chunks.append(
                    {
                        "text": piece,
                        "modality": sec.modality,
                        "section": f"{sec.section} (part {part_idx})",
                        "metadata": sec.metadata,
                    }
                )
                part_idx += 1
            if end >= len(text):
                break
            start = max(end - chunk_overlap, start + 1)
    return chunks

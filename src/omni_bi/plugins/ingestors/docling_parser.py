"""`docling_parser`: parse PDF/DOCX/PPTX via optional Docling Serve, with local pypdf/DOCX fallback."""

from __future__ import annotations

import asyncio
import io
import zipfile
from pathlib import Path
from typing import Any

import httpx
from lxml import etree
from pydantic import BaseModel, ConfigDict, Field, model_validator
from pypdf import PdfReader

from omni_bi.knowledge import make_document, persist_documents
from omni_bi.net.egress import EgressError
from omni_bi.plugins.protocols import IngestResult, PluginContext

SUPPORTED_EXTENSIONS = frozenset({".pdf", ".docx", ".pptx", ".html", ".htm"})
_DOCX_NS = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}


class DoclingParserInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str | None = Field(default=None, description="Local PDF/DOCX/PPTX/HTML path (upload/CLI)")
    url: str | None = Field(default=None, description="Optional public document URL")
    original_filename: str | None = Field(default=None, description="Display filename for uploads")

    @model_validator(mode="after")
    def _one_source(self) -> DoclingParserInput:
        if (self.path is None) == (self.url is None):
            raise ValueError("provide exactly one of path or url")
        return self


def _extract_pdf_pypdf(raw: bytes) -> str:
    reader = PdfReader(io.BytesIO(raw))
    pages: list[str] = []
    for idx, page in enumerate(reader.pages, start=1):
        text = (page.extract_text() or "").strip()
        if text:
            pages.append(f"## Page {idx}\n\n{text}")
    return "\n\n".join(pages)


def _extract_docx_xml(raw: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        if "word/document.xml" not in zf.namelist():
            raise ValueError("invalid DOCX archive (missing word/document.xml)")
        xml_bytes = zf.read("word/document.xml")
    root = etree.fromstring(xml_bytes)
    blocks: list[str] = []
    for para in root.xpath(".//w:p", namespaces=_DOCX_NS):
        texts = [t.text for t in para.xpath(".//w:t", namespaces=_DOCX_NS) if t.text]
        line = "".join(texts).strip()
        if line:
            blocks.append(line)
    return "\n\n".join(blocks)


def _extract_docling_markdown(payload: dict[str, Any]) -> str:
    doc = payload.get("document")
    if isinstance(doc, dict):
        for key in ("md_content", "markdown", "text_content"):
            val = doc.get(key)
            if isinstance(val, str) and val.strip():
                return val
    for key in ("md_content", "markdown", "text"):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            return val
    return ""


async def _call_docling(
    docling_url: str,
    filename: str,
    raw: bytes,
    *,
    timeout_seconds: float,
    transport: httpx.AsyncBaseTransport | None = None,
) -> str:
    endpoint = f"{docling_url.rstrip('/')}/v1/convert/file"
    async with httpx.AsyncClient(timeout=timeout_seconds, transport=transport) as client:
        resp = await client.post(
            endpoint,
            files={"files": (filename, raw)},
            data={"to_formats": "md"},
        )
        resp.raise_for_status()
        payload = resp.json()
    if not isinstance(payload, dict):
        raise ValueError("unexpected Docling response payload")
    md = _extract_docling_markdown(payload)
    if not md.strip():
        raise ValueError("Docling returned empty Markdown content")
    return md


class DoclingParserIngestor:
    name = "docling_parser"
    description = "Parse PDF, DOCX, PPTX, or HTML documents via Docling Serve (with local pypdf/DOCX fallback)."
    InputSchema = DoclingParserInput

    def __init__(self, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._transport = transport

    async def ingest(self, ctx: PluginContext, params: DoclingParserInput) -> IngestResult:
        warnings: list[str] = []
        if params.path is not None:
            path = Path(params.path)
            if not await asyncio.to_thread(path.is_file):
                raise ValueError("file not found")
            display = params.original_filename or path.name
            raw = await asyncio.to_thread(path.read_bytes)
            source_uri = display
        else:
            url = params.url or ""
            try:
                fetched = await ctx.fetcher.fetch(url)
            except EgressError:
                raise
            raw = fetched.body
            display = params.original_filename or Path(url.split("?", 1)[0]).name or "document.pdf"
            source_uri = fetched.url

        ext = Path(display).suffix.lower()
        if ext not in SUPPORTED_EXTENSIONS:
            raise ValueError(f"unsupported document type: {ext or 'none'}")

        # Immutable Bronze landing FIRST before any parsing or transformation.
        blob_hash = await asyncio.to_thread(ctx.blobs.put_bytes, raw)

        markdown = ""
        parser_used = ""
        if ctx.settings.docling_url:
            try:
                markdown = await _call_docling(
                    ctx.settings.docling_url,
                    display,
                    raw,
                    timeout_seconds=ctx.settings.docling_timeout_seconds,
                    transport=self._transport,
                )
                parser_used = "docling"
            except (httpx.HTTPError, ValueError) as exc:
                warnings.append(f"Docling unavailable ({type(exc).__name__}); attempting local fallback")

        if not markdown:
            if ext == ".pdf":
                markdown = await asyncio.to_thread(_extract_pdf_pypdf, raw)
                parser_used = "pypdf"
            elif ext == ".docx":
                markdown = await asyncio.to_thread(_extract_docx_xml, raw)
                parser_used = "docx_xml"
            elif ext in {".html", ".htm"}:
                markdown = raw.decode("utf-8", errors="replace")
                parser_used = "html_raw"
            else:
                raise ValueError(f"DOCLING_URL is required to parse {ext} files")

        if not markdown.strip():
            raise ValueError(f"no readable text extracted from {display}")

        title = Path(display).stem.replace("_", " ").replace("-", " ").strip() or display
        doc = make_document(
            source_plugin=self.name,
            source_uri=source_uri,
            title=title,
            content_md=markdown,
            metadata={"blob_hash": blob_hash, "parser": parser_used, "extension": ext},
        )
        inserted, skipped, persist_warnings = await persist_documents(ctx, [doc])
        warnings.extend(persist_warnings)
        return IngestResult(documents=inserted, skipped_duplicates=skipped, warnings=warnings)


PLUGINS = [DoclingParserIngestor()]

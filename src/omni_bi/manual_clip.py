"""Resolve a blocked source with evidence the user supplies; never refetch it."""

from __future__ import annotations

import asyncio
import hashlib
from io import BytesIO
from typing import NamedTuple

from lxml import etree, html
from PIL import Image, UnidentifiedImageError
from pydantic import BaseModel, ConfigDict
from pypdf import PdfReader
from pypdf.errors import PyPdfError

from omni_bi.acquisition_models import BlockedSource
from omni_bi.knowledge import make_document
from omni_bi.models import Document
from omni_bi.net.extract import article_text, structured_metadata
from omni_bi.plugins.protocols import PluginContext
from omni_bi.store.base import ProjectConflictError, SourceNotFoundError

MAX_CLIP_BYTES = 10_000_000
MAX_CLIP_TEXT = 100_000


class ManualClipResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: BlockedSource
    document: Document


class Clip(NamedTuple):
    content_type: str
    body: str
    extra: dict[str, str | int]


def _html_clip(raw: bytes, url: str) -> Clip:
    markup = raw.decode()
    metadata, _ = structured_metadata(markup, url)
    root = html.document_fromstring(markup)
    complete = html.tostring(root, encoding="unicode")
    text = article_text(complete, url, metadata)
    if not text:
        for node in root.xpath(".//head|.//script|.//style|.//template|.//svg|.//noscript"):
            node.drop_tree()
        text = " ".join(root.text_content().split())
    if not text:
        raise ValueError("manual HTML has no readable text")
    return Clip("text/html", text, metadata.model_dump(exclude_none=True))


def _pdf_clip(raw: bytes) -> Clip:
    try:
        pdf = PdfReader(BytesIO(raw), strict=True)
        if pdf.is_encrypted:
            raise ValueError("encrypted PDF clips are not supported")
        count = len(pdf.pages)
        if not 1 <= count <= 30:
            raise ValueError("PDF clips must have between 1 and 30 pages")
        chunks: list[str] = []
        remaining = MAX_CLIP_TEXT
        for page in pdf.pages:
            text = page.extract_text().strip()
            chunks.append(text[:remaining])
            remaining -= len(chunks[-1])
            if remaining == 0:
                break
    except (PyPdfError, RecursionError, KeyError) as exc:
        raise ValueError("invalid PDF clip") from exc
    return Clip(
        "application/pdf",
        "\n\n".join(filter(None, chunks)) or "PDF clip (no extractable text).",
        {"page_count": count},
    )


def _image_clip(raw: bytes) -> Clip:
    try:
        with Image.open(BytesIO(raw), formats=["PNG", "JPEG", "WEBP"]) as image:
            width, height = image.size
            if width * height > 25_000_000:
                raise ValueError("screenshot exceeds 25 megapixels")
            content_type = Image.MIME.get(image.format or "")
            if content_type is None:
                raise ValueError("unsupported screenshot format")
            image.verify()
    except (UnidentifiedImageError, OSError, SyntaxError, Image.DecompressionBombError) as exc:
        raise ValueError("upload a readable PDF, PNG, JPEG or WebP clip") from exc
    return Clip(
        content_type,
        f"User-supplied screenshot ({width} by {height} pixels).",
        {"width": width, "height": height},
    )


def _parse_clip(raw: bytes, pasted: bool, url: str) -> Clip:
    if not raw.strip():
        raise ValueError("manual clip is empty")
    if pasted:
        try:
            return _html_clip(raw, url)
        except (UnicodeError, etree.LxmlError) as exc:
            raise ValueError("invalid pasted HTML clip") from exc
    return _pdf_clip(raw) if raw.startswith(b"%PDF-") else _image_clip(raw)


async def attach_manual_clip(
    ctx: PluginContext, source_id: str, raw: bytes, *, pasted: bool
) -> ManualClipResponse:
    source = await ctx.store.get_blocked_source(ctx.project_id, source_id)
    if source is None:
        raise SourceNotFoundError("blocked source not found")
    if len(raw) > min(ctx.settings.upload_max_bytes, MAX_CLIP_BYTES):
        raise ValueError("manual clip exceeds the upload size limit")
    clip_hash = hashlib.sha256(raw).hexdigest()
    if source.clip_sha256 is not None and source.clip_sha256 != clip_hash:
        raise ProjectConflictError("blocked source already has a manual clip")
    clip = await asyncio.to_thread(_parse_clip, raw, pasted, source.original_url)
    await asyncio.to_thread(ctx.blobs.put_bytes, raw)
    document = make_document(
        source_plugin="manual_clip",
        source_uri=source.original_url,
        title=str(clip.extra.get("title") or source.metadata.title or "Manual clip"),
        content_md=f"{clip.body[:MAX_CLIP_TEXT]}\n\nManual clip from {source.original_url}\n"
        f"SHA-256: {clip_hash}",
        metadata={
            **clip.extra,
            "content_type": clip.content_type,
            "acquisition_method": "manual_clip",
            "raw_blob": clip_hash,
            "blocked_snapshot_sha256": source.snapshot_sha256,
        },
    )
    # Use local lexical indexing; the original contents are not sent to an embedding service.
    source = await ctx.store.save_manual_clip(ctx.project_id, source_id, document, clip_hash)
    stored = await ctx.store.get_document(
        source.resolved_document_id or "", project_id=ctx.project_id
    )
    if stored is None:
        raise ProjectConflictError("clip document is no longer linked to the project")
    return ManualClipResponse(source=source, document=stored)

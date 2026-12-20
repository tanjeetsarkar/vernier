"""Document normalization, chunking, embedding, and persistence shared by ingestors and tools."""

from __future__ import annotations

import hashlib
import html
import logging
import re
from datetime import datetime
from typing import Any

from omni_bi.models import Document, new_id, utcnow
from omni_bi.plugins.protocols import PluginContext
from omni_bi.store.base import Chunk

log = logging.getLogger(__name__)
CHUNK_CHARS = 1_000
_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"[ \t]+")


def html_fragment_to_text(fragment: str) -> str:
    text = _TAG_RE.sub(" ", fragment)
    return _WS_RE.sub(" ", html.unescape(text)).strip()


def normalize_markdown(text: str) -> str:
    lines = [_WS_RE.sub(" ", line).rstrip() for line in text.replace("\r\n", "\n").split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def content_hash(content_md: str) -> str:
    return hashlib.sha256(normalize_markdown(content_md).encode()).hexdigest()


def make_document(
    *,
    source_plugin: str,
    source_uri: str,
    title: str,
    content_md: str,
    published_at: datetime | None = None,
    metadata: dict[str, Any] | None = None,
) -> Document:
    body = normalize_markdown(content_md)
    return Document(
        id=new_id("doc"),
        source_plugin=source_plugin,
        source_uri=source_uri,
        title=title.strip()[:300] or source_uri,
        content_md=body,
        content_hash=content_hash(body),
        published_at=published_at,
        ingested_at=utcnow(),
        metadata=metadata or {},
    )


def chunk_text(text: str, size: int = CHUNK_CHARS) -> list[str]:
    chunks: list[str] = []
    current = ""
    for para in text.split("\n\n"):
        if current and len(current) + len(para) > size:
            chunks.append(current)
            current = ""
        current = f"{current}\n\n{para}" if current else para
        while len(current) > size:
            chunks.append(current[:size])
            current = current[size:]
    if current.strip():
        chunks.append(current)
    return chunks


async def persist_documents(
    ctx: PluginContext, docs: list[Document]
) -> tuple[list[Document], int, list[str]]:
    """Embed and store documents. Returns (inserted, skipped_duplicates, warnings).

    If the embedding provider is unavailable, documents are still indexed lexically (FTS5).
    """
    inserted: list[Document] = []
    skipped = 0
    warnings: list[str] = []
    for doc in docs:
        texts = chunk_text(f"{doc.title}\n\n{doc.content_md}")
        chunks: list[Chunk] = []
        try:
            vectors = await ctx.llm.embed(texts) if texts else []
            chunks = [
                Chunk(chunk_id=f"{doc.id}:{i}", text=t, embedding=v)
                for i, (t, v) in enumerate(zip(texts, vectors, strict=True))
            ]
        except Exception as exc:  # embedding is best-effort; lexical search still works
            log.warning("embedding unavailable for %s: %s", doc.source_uri, exc)
            if "embeddings unavailable; indexed for keyword search only" not in warnings:
                warnings.append("embeddings unavailable; indexed for keyword search only")
        if await ctx.store.add_document(doc, chunks, project_id=ctx.project_id):
            inserted.append(doc)
        else:
            skipped += 1
    return inserted, skipped, warnings

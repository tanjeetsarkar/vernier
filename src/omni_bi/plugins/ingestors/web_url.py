"""`web_url`: fetch a public web page (SSRF-guarded) and store its main text as a Document."""

from __future__ import annotations

import asyncio
import re

import trafilatura
from pydantic import BaseModel, ConfigDict, Field

from omni_bi.knowledge import html_fragment_to_text, make_document, persist_documents
from omni_bi.models import Document, utcnow
from omni_bi.net.egress import FetchResult
from omni_bi.plugins.protocols import IngestResult, PluginContext

_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)


class WebUrlInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str = Field(description="Public http(s) URL of an article or page")


def page_to_document(fetched: FetchResult, source_plugin: str) -> Document:
    """Extract readable Markdown from HTML (trafilatura, with a tag-stripping fallback)."""
    raw = fetched.text
    body = None
    if "html" in fetched.content_type or raw.lstrip().startswith("<"):
        body = trafilatura.extract(raw, output_format="markdown", include_links=False)
        title_match = _TITLE_RE.search(raw)
        title = html_fragment_to_text(title_match.group(1)) if title_match else fetched.url
        body = body or html_fragment_to_text(raw)
    else:
        title, body = fetched.url, raw
    return make_document(
        source_plugin=source_plugin,
        source_uri=fetched.url,
        title=title,
        content_md=body,
        metadata={
            "fetched_at": utcnow().isoformat(),
            "status_code": fetched.status_code,
            "content_type": fetched.content_type,
            "redirects": fetched.redirects,
        },
    )


class WebUrlIngestor:
    name = "web_url"
    description = "Fetch a public web page and store its main article text with provenance."
    InputSchema = WebUrlInput

    async def ingest(self, ctx: PluginContext, params: WebUrlInput) -> IngestResult:
        fetched = await ctx.fetcher.fetch(params.url)
        if fetched.status_code >= 400:
            raise ValueError(f"fetch failed with HTTP {fetched.status_code}")
        doc = page_to_document(fetched, self.name)
        doc.metadata["raw_blob"] = await asyncio.to_thread(ctx.blobs.put_bytes, fetched.body)
        inserted, skipped, warnings = await persist_documents(ctx, [doc])
        return IngestResult(documents=inserted, skipped_duplicates=skipped, warnings=warnings)


PLUGINS = [WebUrlIngestor()]

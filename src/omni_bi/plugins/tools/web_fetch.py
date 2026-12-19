"""`web_fetch`: fetch a public URL seen in this run and store it as a citeable document.

To prevent data exfiltration through URLs, only URLs that appeared in the user's question, a
`web_search` result, or an existing document's source may be fetched.
"""

from __future__ import annotations

import asyncio
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field

from omni_bi.knowledge import persist_documents
from omni_bi.models import ActivityDetail
from omni_bi.net.egress import EgressError
from omni_bi.plugins.ingestors.web_url import page_to_document
from omni_bi.plugins.protocols import PluginContext, ToolBase, ToolResult

EXCERPT_CHARS = 3_000


class WebFetchInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str = Field(description="A URL from the question or a web_search result")


class WebFetchTool(ToolBase):
    name = "web_fetch"
    description = (
        "Fetch a public page (from the question or a web_search result), store it as a document "
        "with provenance, and return an excerpt plus a citeable doc_* ID."
    )
    InputSchema = WebFetchInput
    uses_web = True
    activity_label = "Fetching a public web page"

    def describe_call(self, params: WebFetchInput) -> list[ActivityDetail]:
        return [ActivityDetail(label="Domain", value=urlparse(params.url).hostname or "invalid")]

    async def execute(self, ctx: PluginContext, params: WebFetchInput) -> ToolResult:
        if not ctx.web_enabled:
            reason = "web access is not enabled for this workspace"
            return ToolResult(ok=False, skipped=True, error=reason, summary=f"Skipped: {reason}")
        if params.url not in ctx.observed_urls:
            reason = (
                "URL was not observed in this run (only question/search-result URLs may be fetched)"
            )
            return ToolResult(ok=False, error=reason, summary="Fetch refused")
        try:
            fetched = await ctx.fetcher.fetch(params.url)
        except EgressError as exc:
            return ToolResult(
                ok=False, error=f"blocked: {exc}", summary="Fetch blocked by egress policy"
            )
        if fetched.status_code >= 400:
            return ToolResult(ok=False, error=f"HTTP {fetched.status_code}", summary="Fetch failed")
        doc = page_to_document(fetched, self.name)
        doc.metadata["raw_blob"] = await asyncio.to_thread(ctx.blobs.put_bytes, fetched.body)
        inserted, _, _ = await persist_documents(ctx, [doc])
        stored = inserted[0] if inserted else doc
        if not inserted:
            hits = await ctx.store.search_documents(doc.title, None, 3)
            existing = next((h for h in hits if h.source_uri == doc.source_uri), None)
            if existing:
                stored = doc.model_copy(update={"id": existing.doc_id})
        return ToolResult(
            ok=True,
            data={
                "doc_id": stored.id,
                "title": stored.title,
                "url": stored.source_uri,
                "excerpt": stored.content_md[:EXCERPT_CHARS],
            },
            citations=[stored.id],
            summary=f"Stored page from {urlparse(stored.source_uri).hostname}",
            details=[ActivityDetail(label=stored.id, value=stored.title[:160])],
        )


PLUGINS = [WebFetchTool()]

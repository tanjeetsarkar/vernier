"""`web_url`: fetch a public web page (SSRF-guarded) and store its main text as a Document."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from omni_bi.knowledge import persist_documents
from omni_bi.net.extract import is_html
from omni_bi.net.providers import ReaderName, read_public_page
from omni_bi.plugins.protocols import IngestResult, PluginContext
from omni_bi.source_acquisition import acquired_document, blocked_ingest


class WebUrlInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str = Field(description="Public http(s) URL of an article or page")
    reader: ReaderName | None = Field(
        default=None, description="Explicitly allow this public URL to be sent to this reader"
    )


class WebUrlIngestor:
    name = "web_url"
    description = "Fetch a public web page and store its main article text with provenance."
    InputSchema = WebUrlInput

    async def ingest(self, ctx: PluginContext, params: WebUrlInput) -> IngestResult:
        result = await ctx.acquisition.acquire(params.url)
        if result.blocked:
            return await blocked_ingest(ctx, params.url, result)
        if (
            params.reader is not None
            and result.method == "http"
            and len(result.text) < 200
            and is_html(result.snapshot)
        ):
            key = (
                ctx.settings.jina_api_key
                if params.reader == "jina"
                else ctx.settings.firecrawl_api_key
            )
            if not key:
                raise ValueError(f"the {params.reader} reader is not configured")
            result = await read_public_page(ctx.acquisition, result, params.reader, key)
        doc = await acquired_document(ctx, result, self.name)
        inserted, skipped, warnings = await persist_documents(ctx, [doc])
        return IngestResult(documents=inserted, skipped_duplicates=skipped, warnings=warnings)


PLUGINS = [WebUrlIngestor()]

"""`rss_news`: parse an RSS/Atom feed (URL or local file) into deduplicated Documents."""

from __future__ import annotations

import asyncio
import calendar
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import feedparser
from pydantic import BaseModel, ConfigDict, Field, model_validator

from omni_bi.knowledge import html_fragment_to_text, make_document, persist_documents
from omni_bi.plugins.protocols import IngestResult, PluginContext
from omni_bi.source_acquisition import blocked_ingest


class RssNewsInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str | None = Field(default=None, description="Public feed URL")
    path: str | None = Field(default=None, description="Local feed file (CLI/upload only)")
    limit: int = Field(default=50, ge=1, le=500)

    @model_validator(mode="after")
    def _one_source(self) -> RssNewsInput:
        if (self.url is None) == (self.path is None):
            raise ValueError("provide exactly one of url or path")
        return self


def _published(entry: Any) -> datetime | None:
    parsed = entry.get("published_parsed") or entry.get("updated_parsed")
    return datetime.fromtimestamp(calendar.timegm(parsed), UTC) if parsed else None


class RssNewsIngestor:
    name = "rss_news"
    description = "Ingest news entries from an RSS or Atom feed with publication dates."
    InputSchema = RssNewsInput

    async def ingest(self, ctx: PluginContext, params: RssNewsInput) -> IngestResult:
        if params.url:
            result = await ctx.acquisition.acquire(params.url, kind="feed")
            if result.blocked:
                return await blocked_ingest(ctx, params.url, result)
            fetched = result.snapshot
            raw, feed_uri = fetched.body, fetched.url
            snapshot = await asyncio.to_thread(ctx.blobs.put_bytes, raw)
        else:
            path = Path(params.path or "")
            raw, feed_uri = await asyncio.to_thread(path.read_bytes), path.name
            snapshot = None
        feed: Any = await asyncio.to_thread(feedparser.parse, raw)
        if feed.bozo and not feed.entries:
            raise ValueError("could not parse feed")
        feed_title = str(feed.feed.get("title", feed_uri))
        docs = []
        for entry in feed.entries[: params.limit]:
            title = html_fragment_to_text(str(entry.get("title", "Untitled")))
            contents = entry.get("content") or []
            body_html = contents[0].get("value", "") if contents else entry.get("summary", "")
            body = html_fragment_to_text(str(body_html))
            link = str(entry.get("link") or feed_uri)
            docs.append(
                make_document(
                    source_plugin=self.name,
                    source_uri=link,
                    title=title,
                    content_md=f"# {title}\n\n{body}",
                    published_at=_published(entry),
                    metadata={
                        "feed": feed_title,
                        "feed_uri": feed_uri,
                        "guid": entry.get("id"),
                        **(
                            {"raw_blob": snapshot, "acquisition_method": "feed"} if snapshot else {}
                        ),
                    },
                )
            )
        inserted, skipped, warnings = await persist_documents(ctx, docs)
        return IngestResult(documents=inserted, skipped_duplicates=skipped, warnings=warnings)


PLUGINS = [RssNewsIngestor()]

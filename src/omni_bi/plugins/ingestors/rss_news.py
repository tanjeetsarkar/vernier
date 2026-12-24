"""`rss_news`: parse an RSS/Atom feed (URL or local file) with persisted ETag/Last-Modified state."""

from __future__ import annotations

import asyncio
import calendar
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import feedparser
from pydantic import BaseModel, ConfigDict, Field, model_validator

from omni_bi.knowledge import html_fragment_to_text, make_document, persist_documents
from omni_bi.models import utcnow
from omni_bi.pipeline.medallion import summarize_cursor_state
from omni_bi.plugins.protocols import IngestResult, PluginContext
from omni_bi.source_acquisition import blocked_ingest


class RssNewsInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str | None = Field(default=None, description="Public feed URL")
    path: str | None = Field(default=None, description="Local feed file (CLI/upload only)")
    limit: int = Field(default=50, ge=1, le=500)
    source_id: str | None = Field(
        default=None, description="Optional schedule source_id for persisting ETag/Last-Modified"
    )

    @model_validator(mode="after")
    def _one_source(self) -> RssNewsInput:
        if (self.url is None) == (self.path is None):
            raise ValueError("provide exactly one of url or path")
        return self


def _published(entry: Any) -> datetime | None:
    parsed = entry.get("published_parsed") or entry.get("updated_parsed")
    return datetime.fromtimestamp(calendar.timegm(parsed), UTC) if parsed else None


def _conditional_headers(cursor: dict[str, Any]) -> dict[str, str]:
    headers: dict[str, str] = {}
    if etag := cursor.get("etag"):
        headers["if-none-match"] = str(etag)
    if last_mod := cursor.get("last_modified"):
        headers["if-modified-since"] = str(last_mod)
    return headers


class RssNewsIngestor:
    name = "rss_news"
    description = "Ingest news entries from an RSS or Atom feed with publication dates."
    InputSchema = RssNewsInput

    async def ingest(self, ctx: PluginContext, params: RssNewsInput) -> IngestResult:
        etag: str | None = None
        last_modified: str | None = None
        schedule_key = params.source_id or params.url
        schedule = (
            await ctx.store.get_sync_schedule_by_source(ctx.project_id, schedule_key)
            if schedule_key is not None
            else None
        )
        prior_cursor = summarize_cursor_state(schedule.cursor_state_json) if schedule else {}

        if params.url:
            extra_headers = _conditional_headers(prior_cursor) or None
            result = await ctx.acquisition.acquire(
                params.url, kind="feed", extra_headers=extra_headers
            )
            if result.blocked:
                return await blocked_ingest(ctx, params.url, result)
            fetched = result.snapshot
            raw, feed_uri = fetched.body, fetched.url
            etag = fetched.headers.get("etag") or prior_cursor.get("etag")
            last_modified = fetched.headers.get("last-modified") or prior_cursor.get("last_modified")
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
            meta: dict[str, Any] = {
                "feed": feed_title,
                "feed_uri": feed_uri,
                "guid": entry.get("id"),
            }
            if snapshot:
                meta["raw_blob"] = snapshot
                meta["acquisition_method"] = "feed"
            if etag:
                meta["etag"] = etag
            if last_modified:
                meta["last_modified"] = last_modified
            docs.append(
                make_document(
                    source_plugin=self.name,
                    source_uri=link,
                    title=title,
                    content_md=f"# {title}\n\n{body}",
                    published_at=_published(entry),
                    metadata=meta,
                )
            )
        inserted, skipped, warnings = await persist_documents(ctx, docs)
        if schedule is not None and params.url:
            next_cursor = {
                **prior_cursor,
                **({"etag": etag} if etag else {}),
                **({"last_modified": last_modified} if last_modified else {}),
                **({"content_hash": snapshot} if snapshot else {}),
                "last_fetched_at": utcnow().isoformat(),
            }
            await ctx.store.update_sync_schedule_cursor(
                schedule.schedule_id,
                json.dumps(next_cursor, sort_keys=True),
                last_run_at=utcnow(),
            )
        return IngestResult(documents=inserted, skipped_duplicates=skipped, warnings=warnings)


PLUGINS = [RssNewsIngestor()]

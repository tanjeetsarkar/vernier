"""`web_url`: fetch a public web page with circuit breaker, backoff, and conditional state."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field

from omni_bi.knowledge import persist_documents
from omni_bi.models import utcnow
from omni_bi.net.acquisition import Acquired, AcquisitionError
from omni_bi.net.extract import is_html
from omni_bi.net.providers import ReaderName, read_public_page
from omni_bi.pipeline.medallion import summarize_cursor_state
from omni_bi.plugins.protocols import IngestResult, PluginContext
from omni_bi.source_acquisition import acquired_document, blocked_ingest


class DomainCircuitBreaker:
    """Bounded per-host circuit breaker for transient acquisition errors (never publisher blocks)."""

    def __init__(
        self,
        *,
        failure_threshold: int = 3,
        cooldown_seconds: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.failure_threshold = failure_threshold
        self.cooldown_seconds = cooldown_seconds
        self._clock = clock
        self._failures: dict[str, int] = {}
        self._open_until: dict[str, float] = {}

    def allow(self, host: str) -> bool:
        key = host.lower()
        until = self._open_until.get(key)
        if until is None:
            return True
        if self._clock() >= until:
            self._open_until.pop(key, None)
            self._failures.pop(key, None)
            return True
        return False

    def record_success(self, host: str) -> None:
        key = host.lower()
        self._failures.pop(key, None)
        self._open_until.pop(key, None)

    def record_failure(self, host: str) -> None:
        key = host.lower()
        count = self._failures.get(key, 0) + 1
        self._failures[key] = count
        if count >= self.failure_threshold:
            self._open_until[key] = self._clock() + self.cooldown_seconds


def _is_retryable_error(exc: AcquisitionError) -> bool:
    msg = str(exc).lower()
    return any(tok in msg for tok in ("timed out", "http 5", "http 429", "failed ("))


class WebUrlInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str = Field(description="Public http(s) URL of an article or page")
    reader: ReaderName | None = Field(
        default=None, description="Explicitly allow this public URL to be sent to this reader"
    )
    source_id: str | None = Field(
        default=None, description="Optional schedule source_id for persisting ETag/Last-Modified"
    )


class WebUrlIngestor:
    name = "web_url"
    description = "Fetch a public web page and store its main article text with provenance."
    InputSchema = WebUrlInput

    def __init__(
        self,
        *,
        circuit_breaker: DomainCircuitBreaker | None = None,
        max_retries: int = 2,
        base_backoff_seconds: float = 0.5,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.circuit_breaker = circuit_breaker or DomainCircuitBreaker()
        self.max_retries = max_retries
        self.base_backoff_seconds = base_backoff_seconds
        self._sleep = sleep

    async def _acquire_with_resilience(
        self, ctx: PluginContext, url: str, extra_headers: dict[str, str] | None
    ) -> Acquired:
        host = (urlsplit(url).hostname or "").lower()
        if host and not self.circuit_breaker.allow(host):
            raise AcquisitionError(f"circuit open for host {host}; retry after cooldown")

        last_exc: AcquisitionError | None = None
        for attempt in range(self.max_retries + 1):
            try:
                result = await ctx.acquisition.acquire(url, extra_headers=extra_headers)
                if host:
                    self.circuit_breaker.record_success(host)
                return result
            except AcquisitionError as exc:
                last_exc = exc
                if host:
                    self.circuit_breaker.record_failure(host)
                if (
                    attempt >= self.max_retries
                    or not _is_retryable_error(exc)
                    or (host and not self.circuit_breaker.allow(host))
                ):
                    raise
                await self._sleep(self.base_backoff_seconds * (2**attempt))
        assert last_exc is not None
        raise last_exc

    async def ingest(self, ctx: PluginContext, params: WebUrlInput) -> IngestResult:
        schedule = (
            await ctx.store.get_sync_schedule_by_source(ctx.project_id, params.source_id or params.url)
        )
        prior_cursor = summarize_cursor_state(schedule.cursor_state_json) if schedule else {}
        extra_headers: dict[str, str] = {}
        if etag := prior_cursor.get("etag"):
            extra_headers["if-none-match"] = str(etag)
        if last_mod := prior_cursor.get("last_modified"):
            extra_headers["if-modified-since"] = str(last_mod)

        result = await self._acquire_with_resilience(ctx, params.url, extra_headers or None)
        if result.blocked:
            # Never retry or trip bypass logic on publisher blocks.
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
        etag_val = result.snapshot.headers.get("etag") or prior_cursor.get("etag")
        last_mod_val = result.snapshot.headers.get("last-modified") or prior_cursor.get("last_modified")
        if etag_val:
            doc.metadata["etag"] = etag_val
        if last_mod_val:
            doc.metadata["last_modified"] = last_mod_val

        inserted, skipped, warnings = await persist_documents(ctx, [doc])
        if schedule is not None:
            next_cursor = {
                **prior_cursor,
                **({"etag": etag_val} if etag_val else {}),
                **({"last_modified": last_mod_val} if last_mod_val else {}),
                "content_hash": doc.content_hash,
                "last_fetched_at": utcnow().isoformat(),
            }
            await ctx.store.update_sync_schedule_cursor(
                schedule.schedule_id,
                json.dumps(next_cursor, sort_keys=True),
                last_run_at=utcnow(),
            )
        return IngestResult(documents=inserted, skipped_duplicates=skipped, warnings=warnings)


PLUGINS = [WebUrlIngestor()]

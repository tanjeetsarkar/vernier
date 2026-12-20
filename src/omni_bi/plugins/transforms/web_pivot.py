"""Search a minimized public query and cite only acquired, accessible pages."""

from __future__ import annotations

import asyncio
import hashlib
from typing import TYPE_CHECKING

import httpx
from pydantic import BaseModel, Field

from omni_bi.investigation_models import CanonicalEntity, EntitySchema, TransformResult
from omni_bi.net.acquisition import AcquisitionError
from omni_bi.net.egress import EgressError
from omni_bi.net.search import minimize_query, search_with_telemetry, select_search_provider
from omni_bi.plugins.protocols import PluginContext
from omni_bi.plugins.transforms._evidence import Evidence, StrictInput

if TYPE_CHECKING:
    from omni_bi.config import Settings

_SOURCE = "Public Web Acquisition"


class WebPivotInput(StrictInput):
    query: str = Field(
        min_length=2, max_length=300, description="Explicit public-information query"
    )
    max_results: int = Field(default=3, ge=1, le=5)


class WebPivotTransform:
    name = "web_pivot"
    description = "Search the public web and collect citeable pages or blocked-source notices."
    input_schemas: tuple[EntitySchema, ...] = ("Organization", "Facility", "Person", "Domain")
    cache_ttl_seconds = 3600
    version = "1"
    uses_web = True
    InputSchema: type[BaseModel] = WebPivotInput

    def availability(self, settings: Settings) -> str | None:
        return None if settings.web_search_configured else "No public search provider configured."

    async def run(
        self, ctx: PluginContext, entity: CanonicalEntity, params: WebPivotInput
    ) -> TransformResult:
        evidence = Evidence(ctx)
        if not evidence.web_allowed():
            return evidence.result
        provider = await select_search_provider(ctx)
        if provider is None:
            evidence.note("No configured public search provider is eligible.")
            evidence.mark_failure()
            return evidence.result
        private_terms = ctx.private_terms | {
            token for term in ctx.private_terms for token in term.split()
        }
        minimized = minimize_query(params.query, private_terms)
        if minimized.query is None:
            evidence.note("The query could not be safely separated from workspace data.")
            return evidence.result
        if minimized.removed:
            evidence.note("Private or excess terms were removed before searching.", level="info")
        limit = min(params.max_results, ctx.settings.web_search_max_results)
        if limit <= 0:
            return evidence.result
        try:
            async with asyncio.timeout(ctx.settings.fetch_timeout_seconds):
                leads = await search_with_telemetry(ctx, provider, minimized.query, limit)
        except (TimeoutError, httpx.HTTPError, ValueError) as exc:
            evidence.mark_failure(exc)
            evidence.note("The configured public search provider could not be reached.")
            return evidence.result

        seen: set[str] = set()
        for lead in leads[:limit]:
            try:
                parsed = httpx.URL(lead.url).copy_with(fragment=None)
            except httpx.InvalidURL:
                continue
            url = str(parsed)
            if (
                url in seen
                or parsed.scheme not in {"http", "https"}
                or not parsed.host
                or parsed.userinfo
            ):
                continue
            seen.add(url)
            await _fetch_lead(evidence, entity.id, url)
        return evidence.result


async def _fetch_lead(evidence: Evidence, source_entity_id: str, url: str) -> None:
    try:
        outcome = await evidence.ctx.acquisition.acquire(url)
    except (AcquisitionError, EgressError) as exc:
        evidence.mark_failure(exc)
        evidence.note(
            "A public search result could not be acquired or was refused by egress policy."
        )
        return
    if outcome.blocked is not None:
        await evidence.blocked(url, outcome)
        return
    raw = await evidence.capture(outcome.snapshot)
    if outcome.secondary_snapshot is not None:
        await evidence.capture(outcome.secondary_snapshot)
    excerpt = outcome.text.strip()[:2000]
    if not excerpt:
        evidence.note("A public search result returned no readable page text.", level="info")
        return
    title = outcome.metadata.title or raw.url
    url_key = len(raw.url) <= 250
    target = evidence.candidate(
        "Document",
        title,
        "url" if url_key else "url_sha256",
        raw.url if url_key else hashlib.sha256(raw.url.encode()).hexdigest(),
    )
    claims = [
        evidence.statement(target, prop, value, _SOURCE, raw, reliability="C", confidence=65)
        for prop, value in (
            ("public_url", raw.url),
            ("page_title", title),
            ("page_excerpt", excerpt),
        )
    ]
    evidence.link(
        source_entity_id, target, "public_search_result", claims, status="inferred", confidence=30
    )


PLUGINS = [WebPivotTransform()]

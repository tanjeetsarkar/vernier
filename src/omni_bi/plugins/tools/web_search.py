"""`web_search`: opt-in public discovery. Sends only a minimized query; results are leads.

Search snippets are *not* citeable evidence: fetch a result with `web_fetch` to turn it into a
stored, citeable document.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import httpx
from pydantic import BaseModel, ConfigDict, Field

from omni_bi.models import ActivityDetail
from omni_bi.net.search import (
    minimize_query,
    search_with_telemetry,
    select_search_provider,
    source_exception_outcome,
)
from omni_bi.plugins.protocols import PluginContext, ToolBase, ToolResult

if TYPE_CHECKING:
    from omni_bi.config import Settings


class WebSearchInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=2, max_length=300, description="Public-information search query")
    max_results: int = Field(default=5, ge=1, le=10)
    provider: str | None = Field(
        default=None,
        max_length=100,
        description="Use a named configured provider only if requested",
    )


class WebSearchTool(ToolBase):
    name = "web_search"
    description = (
        "Search the public web for external context (news, market events, public facts). "
        "Use generic public terms only — never include table names, column names, or private "
        "workspace values. Results are unverified leads (not citable); call web_fetch on a "
        "returned URL before relying on or citing it. Leave `provider` unset unless requested."
    )
    InputSchema = WebSearchInput
    uses_web = True
    activity_label = "Searching the public web"

    def availability(self, settings: Settings) -> str | None:
        return None if settings.web_search_configured else "no search provider configured"

    async def execute(self, ctx: PluginContext, params: WebSearchInput) -> ToolResult:
        if not ctx.web_search_effective:
            reason = (
                "web search is not enabled for this workspace"
                if ctx.configured_search_providers
                else "no search provider configured"
            )
            return ToolResult(ok=False, skipped=True, error=reason, summary=f"Skipped: {reason}")
        minimized = minimize_query(params.query, ctx.private_terms)
        removed = ActivityDetail(
            label="Removed before sending", value=", ".join(minimized.removed) or "nothing"
        )
        if minimized.query is None:
            reason = "query could not be safely separated from workspace data"
            return ToolResult(
                ok=False,
                skipped=True,
                error=reason,
                summary=f"Skipped: {reason}",
                details=[removed],
            )
        provider = await select_search_provider(ctx, params.provider)
        if provider is None:
            reason = (
                "requested search provider is not configured"
                if params.provider is not None
                else "no configured search provider is eligible for automatic routing"
            )
            return ToolResult(ok=False, skipped=True, error=reason, summary=f"Skipped: {reason}")
        limit = min(params.max_results, ctx.settings.web_search_max_results)
        try:
            results = await search_with_telemetry(ctx, provider, minimized.query, limit)
        except (ValueError, httpx.HTTPError, TimeoutError) as exc:
            reason = (
                "configured search provider blocked access"
                if source_exception_outcome(exc) == "blocked"
                else "configured search provider failed"
            )
            return ToolResult(ok=False, error=reason, summary=reason.capitalize())
        return ToolResult(
            ok=True,
            data={
                "query_sent": minimized.query,
                "note": "Leads only; fetch before citing.",
                "results": [r.model_dump() for r in results],
            },
            leads=[r.url for r in results],
            summary=f"{len(results)} public result(s) found (leads, not yet evidence)",
            details=[
                ActivityDetail(label="Query sent", value=minimized.query),
                removed,
                ActivityDetail(
                    label="Domains",
                    value=", ".join(dict.fromkeys(r.domain for r in results)) or "none",
                ),
            ],
        )


PLUGINS = [WebSearchTool()]

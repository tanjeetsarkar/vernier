"""Deterministic, explainable source routing: decide *where to look* before the model reasons.

For every question the router considers all source families at once — registered datasets,
workspace documents, the public web, and MCP tools — and emits a `sources_planned` event that
says which were selected or skipped and why. Probes run as visible steps:

* **Datasets** — prompt terms are matched against table/column names, then a bounded,
  read-only value probe checks low-cardinality text columns for literal mentions
  (e.g. "Northeast"), so routing reflects real data, not just schema names.
* **Documents** — hybrid keyword + semantic search over ingested documents.
* **Public web** — only when the workspace opted in and a provider is configured; it is
  selected for outside-world questions or when the workspace has no relevant evidence. The
  probe sends only a minimized query (see `net.search.minimize_query`).

The resulting plan is given to the model as untrusted context; it can still call any offered
tool, but starts from the most promising sources.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from typing import Any, Literal

from omni_bi.harness.events import RunEventBus, StepRecorder
from omni_bi.harness.intents import URL_RE, detect_intents, terms
from omni_bi.harness.probes import DatasetMatch, probe_datasets, probe_documents, probe_web
from omni_bi.models import (
    ActivityDetail,
    Dataset,
    SearchHit,
    SourceCandidate,
    SourcesPlannedPayload,
    utcnow,
)
from omni_bi.net.search import ranked_search_providers
from omni_bi.plugins.protocols import PluginContext
from omni_bi.plugins.registry import PluginRegistry

__all__ = [
    "DataCoverage",
    "RoutingPlan",
    "SourceRouter",
    "compute_data_coverage",
    "detect_intents",
    "terms",
]

DataCoverage = Literal["SUFFICIENT", "PARTIAL", "MISSING"]


def compute_data_coverage(
    intents: list[str], matches: list[DatasetMatch], hits: list[SearchHit]
) -> DataCoverage:
    """Classify how completely local workspace sources cover the prompt's detected intents."""
    if not matches and not hits:
        return "MISSING"
    if "external" in intents:
        return "PARTIAL"
    if "quantitative" in intents and not matches:
        return "PARTIAL"
    if "explanatory" in intents and not hits:
        return "PARTIAL"
    return "SUFFICIENT"


@dataclass
class RoutingPlan:
    intents: list[str]
    candidates: list[SourceCandidate]
    plan_text: str
    observed_ids: set[str] = field(default_factory=set[str])
    observed_urls: set[str] = field(default_factory=set[str])
    private_terms: set[str] = field(default_factory=set[str])
    leads: list[dict[str, str]] = field(default_factory=list[dict[str, str]])
    data_coverage: DataCoverage = "MISSING"


class SourceRouter:
    def __init__(self, registry: PluginRegistry, bus: RunEventBus) -> None:
        self.registry = registry
        self.bus = bus

    async def plan(
        self, run_id: str, prompt: str, ctx: PluginContext, web_reason: str | None
    ) -> RoutingPlan:
        recorder = StepRecorder(self.bus, run_id)
        intents = detect_intents(prompt)
        datasets = await ctx.store.list_datasets(project_id=ctx.project_id)
        private = {d.name for d in datasets} | {c.name for d in datasets for c in d.columns}
        ctx.private_terms |= private
        prompt_urls = set(URL_RE.findall(prompt))
        ctx.observed_urls |= prompt_urls
        async with recorder.step("routing", "Deciding where to look") as routing:
            web_available = bool(await ranked_search_providers(ctx))
            if ctx.web_search_effective and not web_available:
                web_reason = "no configured search provider is eligible for automatic routing"
            web_upfront = web_available and "external" in intents
            probes: list[Any] = [
                probe_datasets(recorder, ctx, prompt, datasets),
                probe_documents(recorder, ctx, prompt),
            ]
            if web_upfront:
                probes.append(probe_web(self.registry, recorder, ctx, prompt))
            results = await asyncio.gather(*probes)
            matches: list[DatasetMatch] = results[0]
            hits: list[SearchHit] = results[1]
            leads: list[dict[str, str]] = results[2] if web_upfront else []
            web_selected, web_why = self._web_decision(
                web_available, intents, matches, hits, web_reason
            )
            if web_selected and not web_upfront:
                leads = await probe_web(self.registry, recorder, ctx, prompt)
            candidates = self._candidates(
                datasets, matches, hits, intents, web_selected, web_why, leads
            )
            payload = SourcesPlannedPayload(
                step_id=routing.id, intents=intents, candidates=candidates
            )
            await self.bus.publish(run_id, "sources_planned", payload)
            chosen = [c.name for c in candidates if c.selected and c.kind != "document"]
            routing.summary = (
                f"Looking in: {', '.join(chosen)}"
                if chosen
                else "No source matched; will ask the model to explore"
            )
            routing.details = [ActivityDetail(label="Intent", value=", ".join(intents))]
        coverage = compute_data_coverage(intents, matches, hits)
        plan = RoutingPlan(
            intents=intents,
            candidates=candidates,
            plan_text=self._plan_text(intents, matches, hits, leads, candidates),
            private_terms=private,
            observed_urls=prompt_urls | {lead["url"] for lead in leads},
            leads=leads,
            data_coverage=coverage,
        )
        plan.observed_ids = {m.dataset.id for m in matches} | {h.doc_id for h in hits}
        ctx.observed_ids |= plan.observed_ids
        ctx.observed_urls |= plan.observed_urls
        return plan

    @staticmethod
    def _web_decision(
        web_available: bool,
        intents: list[str],
        matches: list[DatasetMatch],
        hits: list[SearchHit],
        web_reason: str | None,
    ) -> tuple[bool, str]:
        if not web_available:
            return False, f"Skipped: {web_reason or 'public web search unavailable'}"
        if "external" in intents:
            return True, "Question asks about the outside world (news, market, or recent events)"
        if not matches and not hits:
            return True, "No workspace source covers this question"
        if "explanatory" in intents and not hits:
            return True, "Question asks why, and no workspace document explains it"
        return False, "Workspace evidence looks sufficient; the model may still search if needed"

    def _candidates(
        self,
        datasets: list[Dataset],
        matches: list[DatasetMatch],
        hits: list[SearchHit],
        intents: list[str],
        web_selected: bool,
        web_why: str,
        leads: list[dict[str, str]],
    ) -> list[SourceCandidate]:
        by_id = {m.dataset.id: m for m in matches}
        out: list[SourceCandidate] = []
        for ds in datasets:
            m = by_id.get(ds.id)
            if m:
                bits = [
                    f"columns {', '.join(m.schema_terms)}" if m.schema_terms else "",
                    f"contains {', '.join(m.values[:4])}" if m.values else "",
                ]
                reason = "Matches " + " and ".join(b for b in bits if b)
            elif "quantitative" in intents:
                reason = "Question is quantitative but no column or value of this table matches"
            else:
                reason = "No column or value matches the question"
            out.append(
                SourceCandidate(
                    source_id=ds.id,
                    kind="dataset",
                    name=ds.name,
                    selected=m is not None,
                    reason=reason,
                    score=m.score if m else 0.0,
                )
            )
        out.append(
            SourceCandidate(
                source_id="documents",
                kind="documents",
                name="Workspace documents",
                selected=bool(hits),
                reason=f"{len(hits)} relevant document(s) found by keyword/semantic search"
                if hits
                else "No ingested document is relevant",
                score=float(len(hits)),
            )
        )
        out += [
            SourceCandidate(
                source_id=h.doc_id,
                kind="document",
                name=h.title[:120],
                selected=True,
                reason=f"{h.match} match",
                score=round(h.score, 4),
            )
            for h in hits
        ]
        out.append(
            SourceCandidate(
                source_id="web",
                kind="web",
                name="Public web",
                selected=web_selected,
                reason=web_why + (f" ({len(leads)} lead(s) found)" if web_selected else ""),
                score=float(len(leads)),
            )
        )
        for name in sorted(self.registry.tools):
            if self.registry.origin_of(name) == "mcp":
                out.append(
                    SourceCandidate(
                        source_id=name,
                        kind="mcp",
                        name=name,
                        selected=False,
                        reason="Available on demand as a read-only MCP tool",
                    )
                )
        return out

    @staticmethod
    def _plan_text(
        intents: list[str],
        matches: list[DatasetMatch],
        hits: list[SearchHit],
        leads: list[dict[str, str]],
        candidates: list[SourceCandidate],
    ) -> str:
        plan: dict[str, Any] = {
            "current_date_utc": utcnow().date().isoformat(),
            "intents": intents,
            "datasets": [
                {
                    "id": m.dataset.id,
                    "table": m.dataset.name,
                    "row_count": m.dataset.row_count,
                    "columns": [f"{c.name} ({c.dtype})" for c in m.dataset.columns],
                    "matched_values": m.values,
                }
                for m in matches
            ],
            "documents": [
                {
                    "doc_id": h.doc_id,
                    "title": h.title,
                    "snippet": h.snippet[:300],
                    "published_at": h.published_at.isoformat() if h.published_at else None,
                }
                for h in hits
            ],
            "web_leads": [
                {"title": lead.get("title", ""), "url": lead.get("url", "")} for lead in leads
            ],
            "skipped": [
                f"{c.name}: {c.reason}"
                for c in candidates
                if not c.selected and c.kind != "document"
            ],
        }
        return json.dumps(plan, indent=1, default=str)

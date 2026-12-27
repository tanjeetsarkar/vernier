"""Multi-facet research planner: local-first audit, pack selection, parallel facet acquisition.

Executes Milestone 6.2 of Vernier v1.1:
1. Audits existing project documents, datasets, and optional LivingReport/Ontology inputs to mark
   facets already backed by fresh local evidence as `covered_locally`.
2. Selects an enabled `ResearchPack` (keyword-first, optional LLM fallback).
3. Builds 4-6 orthogonal facet queries and immediately emits `research_plan_ready` via SSE.
4. Acquires uncovered facets concurrently (semaphore-bounded) via `WebOrganizer` with `facet_id`
   tagging and URL deduplication, emitting `facet_completed` as each facet finishes.
5. Extracts structured comparison rows across acquired facets into a scoped Silver Parquet table
   `research_compare_<run_id>`.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Collection, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

import httpx
from pydantic import BaseModel, Field

from omni_bi.harness.events import (
    FacetCompletedPayload,
    FacetEventStatus,
    ResearchPlanFacetPayload,
    ResearchPlanReadyPayload,
    RunEventBus,
)
from omni_bi.harness.intents import STOPWORDS, WORD_RE
from omni_bi.harness.llm import chat_with_options, extract_json_object
from omni_bi.harness.routing import RoutingPlan
from omni_bi.harness.web_organizer import (
    ExtractedTableInfo,
    WebOrganizer,
    extract_structured_rows,
    materialize_extracted_table,
)
from omni_bi.models import Dataset, Document, new_id, utcnow
from omni_bi.net.search import (
    minimize_query,
    search_with_telemetry,
    select_search_provider,
    source_exception_outcome,
)
from omni_bi.plugins.packs import (
    BUILTIN_PACKS,
    ResearchPack,
    get_pack_by_id,
    select_pack_for_query,
)
from omni_bi.plugins.protocols import PluginContext

log = logging.getLogger(__name__)

MAX_TOTAL_FACETS = 6
DEFAULT_MAX_FACETS_PER_RUN = 5
DEFAULT_MAX_CONCURRENCY = 3
DEFAULT_MAX_URLS_PER_FACET = 3
DEFAULT_MIN_LOCAL_SOURCES = 2
DEFAULT_MAX_AGE_DAYS = 30
LOCAL_DOC_AUDIT_LIMIT = 200

_LEADING_FRAME_RE = re.compile(
    r"^(?:"
    r"give\s+me\s+(?:a|an)\s+(?:full\s+)?overview\s+of|"
    r"tell\s+me\s+about|"
    r"do\s+(?:a|an)\s+(?:deep\s+dive|analysis|research)\s+(?:on|into|of)|"
    r"deep\s+dive\s+(?:on|into)|"
    r"overview\s+of|"
    r"pros\s+and\s+cons\s+of|"
    r"what\s+(?:is|are)|"
    r"research|analyze|analyse|compare|investigate|explain|evaluate|review|explore"
    r")\s+",
    re.IGNORECASE,
)
_TRAILING_FILLER_RE = re.compile(
    r"\s+(?:and\s+its\s+competitors|and\s+alternatives|vs\.?\s+competitors|"
    r"pros\s+and\s+cons|overview|in\s+detail)$",
    re.IGNORECASE,
)
_QUANT_FACET_HINTS = (
    "metric",
    "data",
    "quantitative",
    "benchmark",
    "dataset",
    "financial",
    "pricing",
    "clinical",
    "efficacy",
)
_FACET_SYNONYMS: dict[str, tuple[str, ...]] = {
    "overview": ("overview", "definition", "summary", "mechanism", "model", "capabilities"),
    "competitor": ("competitor", "competitors", "alternative", "alternatives", "generic", "generics"),
    "review": ("review", "reviews", "sentiment", "feedback", "rating", "patient", "clinician"),
    "risk": ("risk", "risks", "con", "cons", "drawback", "side", "effect", "effects", "warning"),
    "strength": ("strength", "strengths", "pro", "pros", "benefit", "benefits", "advantage"),
    "metric": (
        "metric",
        "metrics",
        "data",
        "benchmark",
        "benchmarks",
        "efficacy",
        "revenue",
        "pricing",
        "price",
    ),
}
FacetOutcomeStatus = Literal["completed", "skipped", "blocked", "failed"]


class FacetPlan(BaseModel):
    facet_id: str
    label: str
    search_query: str
    status: FacetEventStatus = "pending"
    local_source_ids: list[str] = Field(default_factory=list)


class ResearchPlan(BaseModel):
    pack_id: str
    subject: str
    facets: list[FacetPlan]
    suggested_transforms: list[str] = Field(default_factory=list)


class FacetOutcome(BaseModel):
    facet_id: str
    status: FacetOutcomeStatus
    doc_ids: list[str] = Field(default_factory=list)
    blocked_count: int = 0
    error: str | None = None


class ResearchExecutionResult(BaseModel):
    plan: ResearchPlan
    outcomes: list[FacetOutcome] = Field(default_factory=list)
    documents: list[Document] = Field(default_factory=list)
    comparison_table: ExtractedTableInfo | None = None


def facet_slug(label: str) -> str:
    """Turn a human facet label into a deterministic snake_case identifier."""
    slug = re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")
    return slug[:48].strip("_") or "facet"


def extract_subject(query: str) -> str:
    """Extract a concise research subject by stripping common framing verbs and filler."""
    cleaned = " ".join(query.strip().split()).strip("?.!,;:")
    for _ in range(2):
        updated = _LEADING_FRAME_RE.sub("", cleaned).strip("?.!,;:")
        if not updated or updated == cleaned:
            break
        cleaned = updated
    cleaned = _TRAILING_FILLER_RE.sub("", cleaned).strip("?.!,;:")
    if not cleaned:
        cleaned = " ".join(query.strip().split()).strip("?.!,;:")
    return cleaned[:80].strip() or "topic"


def build_facet_query(subject: str, facet_label: str) -> str:
    """Generate a concise public search query tailored to a subject and facet angle."""
    lower = facet_label.lower()
    if any(k in lower for k in ("competit", "alternat", "generic", "similar")):
        suffix = "competitors alternatives comparison"
    elif any(k in lower for k in ("review", "sentiment", "patient", "clinician", "developer", "analyst")):
        suffix = "user reviews sentiment"
    elif any(k in lower for k in ("side effect", "contraindic")):
        suffix = "side effects risks pros cons"
    elif any(k in lower for k in ("pros", "cons", "risk", "strength")):
        suffix = "pros cons risks"
    elif any(k in lower for k in ("pricing", "ecosystem", "integrat")):
        suffix = "pricing integrations"
    elif any(k in lower for k in ("benchmark", "dataset", "metric", "efficac", "financial", "market data", "quantitative")):
        suffix = "data metrics benchmarks"
    elif any(k in lower for k in ("overview", "mechanism", "definition", "business model", "capabilit")):
        suffix = "overview"
    else:
        suffix = facet_label
    return " ".join(f"{subject} {suffix}".split())[:120]


def _content_tokens(text: str) -> set[str]:
    return {t for t in WORD_RE.findall(text.lower()) if len(t) >= 2 and t not in STOPWORDS}


def _facet_match_terms(facet_label: str) -> set[str]:
    base = _content_tokens(facet_label)
    expanded = set(base)
    for synonyms in _FACET_SYNONYMS.values():
        if base & set(synonyms):
            expanded.update(synonyms)
    return expanded


def _is_fresh(timestamp: datetime, cutoff: datetime) -> bool:
    normalized = timestamp if timestamp.tzinfo is not None else timestamp.replace(tzinfo=UTC)
    return normalized >= cutoff


def _is_quant_facet(facet_label: str) -> bool:
    lower = facet_label.lower()
    return any(hint in lower for hint in _QUANT_FACET_HINTS)


def _match_local_sources(
    *,
    facet_id: str,
    facet_label: str,
    subject: str,
    subject_terms: set[str],
    docs: Sequence[Document],
    datasets: Sequence[Dataset],
    cutoff: datetime,
) -> list[str]:
    facet_terms = _facet_match_terms(facet_label)
    quant = _is_quant_facet(facet_label)
    subject_lower = subject.lower()
    matched: list[str] = []

    for doc in docs:
        if not _is_fresh(doc.ingested_at, cutoff):
            continue
        tagged_facet = str(doc.metadata.get("facet_id") or "").strip().lower()
        tagged_subject = str(doc.metadata.get("subject") or "").strip().lower()
        if tagged_facet == facet_id and (not tagged_subject or tagged_subject == subject_lower):
            matched.append(doc.id)
            continue
        doc_text = f"{doc.title}\n{doc.content_md}".lower()
        doc_tokens = _content_tokens(doc_text)
        has_subject = (
            not subject_terms
            or subject_lower in doc_text
            or bool(subject_terms & doc_tokens)
        )
        if has_subject and (facet_terms & doc_tokens):
            matched.append(doc.id)

    if quant:
        for ds in datasets:
            if not _is_fresh(ds.ingested_at, cutoff):
                continue
            ds_text = f"{ds.name.replace('_', ' ')} {' '.join(c.name.replace('_', ' ') for c in ds.columns)}"
            ds_tokens = _content_tokens(ds_text)
            if (not subject_terms or bool(subject_terms & ds_tokens)) and (
                not facet_terms or bool(facet_terms & ds_tokens) or bool(subject_terms & ds_tokens)
            ):
                matched.append(ds.id)

    return list(dict.fromkeys(matched))


async def _read_html_blob_if_needed(doc: Document, ctx: PluginContext) -> str:
    if "|" in doc.content_md and "---" in doc.content_md:
        return ""
    content_type = str(doc.metadata.get("content_type") or "").lower()
    raw_blob = doc.metadata.get("raw_blob")
    if "html" not in content_type or not isinstance(raw_blob, str) or not raw_blob:
        return ""
    if not ctx.blobs.exists(raw_blob):
        return ""
    try:
        raw_bytes = await asyncio.to_thread(ctx.blobs.path_for(raw_blob).read_bytes)
    except OSError:
        return ""
    return raw_bytes.decode("utf-8", errors="replace")


async def _llm_select_pack(
    query: str, enabled_packs: Sequence[ResearchPack], ctx: PluginContext
) -> ResearchPack | None:
    options = [
        {"pack_id": p.pack_id, "name": p.name, "description": p.description}
        for p in enabled_packs
    ]
    messages = [
        {
            "role": "system",
            "content": (
                "Select the single best ResearchPack pack_id for the user query. "
                'Reply strictly with JSON: {"pack_id": "<id>"}.'
            ),
        },
        {
            "role": "user",
            "content": json.dumps({"query": query, "packs": options}),
        },
    ]
    try:
        response = await chat_with_options(
            ctx.llm,
            messages,
            [],
            temperature=0.0,
            response_format={"type": "json_object"},
        )
        if not response.content:
            return None
        parsed = json.loads(extract_json_object(response.content))
        chosen = str(parsed.get("pack_id") or "").strip() if isinstance(parsed, dict) else ""
    except Exception as exc:
        log.debug("LLM pack selection fallback skipped (%s)", type(exc).__name__)
        return None
    return get_pack_by_id(chosen, enabled_packs) if chosen else None


class ResearchPlanner:
    """Plans and executes local-first, multi-facet web research runs."""

    def __init__(
        self,
        *,
        bus: RunEventBus | None = None,
        max_concurrency: int = DEFAULT_MAX_CONCURRENCY,
        max_facets_per_run: int = DEFAULT_MAX_FACETS_PER_RUN,
        max_urls_per_facet: int = DEFAULT_MAX_URLS_PER_FACET,
        min_local_sources: int = DEFAULT_MIN_LOCAL_SOURCES,
        max_age_days: int = DEFAULT_MAX_AGE_DAYS,
        use_llm_pack_fallback: bool = False,
    ) -> None:
        self.bus = bus
        self.max_concurrency = max(1, max_concurrency)
        self.max_facets_per_run = max(1, max_facets_per_run)
        self.max_urls_per_facet = max(1, max_urls_per_facet)
        self.min_local_sources = max(1, min_local_sources)
        self.max_age_days = max(0, max_age_days)
        self.use_llm_pack_fallback = use_llm_pack_fallback

    async def plan(
        self,
        query: str,
        ctx: PluginContext,
        *,
        packs: Sequence[ResearchPack] | None = None,
        covered_facets: Collection[str] | None = None,
        ontology_labels: Collection[str] | None = None,
        extra_facets: Sequence[str] | None = None,
    ) -> ResearchPlan:
        """Audit local coverage, select a ResearchPack, build facets, emit `research_plan_ready`."""
        pool = list(packs) if packs is not None else BUILTIN_PACKS
        enabled_packs = [p for p in pool if p.enabled] or [BUILTIN_PACKS[0]]
        pack = select_pack_for_query(query, pool)
        if pack.pack_id == "general" and self.use_llm_pack_fallback:
            suggested = await _llm_select_pack(query, enabled_packs, ctx)
            if suggested is not None:
                pack = suggested

        subject = extract_subject(query)
        subject_terms = _content_tokens(subject)
        if ontology_labels:
            query_lower = query.lower()
            for label in ontology_labels:
                if label.strip() and label.strip().lower() in query_lower:
                    subject_terms |= _content_tokens(label)

        docs = await ctx.store.list_documents(
            limit=LOCAL_DOC_AUDIT_LIMIT, project_id=ctx.project_id
        )
        datasets = await ctx.store.list_datasets(project_id=ctx.project_id)
        cutoff = utcnow() - timedelta(days=self.max_age_days)
        covered_normalized = {f.strip().lower() for f in (covered_facets or ()) if f.strip()}

        raw_labels = list(pack.default_facets)
        for extra in extra_facets or ():
            label = extra.strip()
            if label and label.lower() not in {r.lower() for r in raw_labels}:
                raw_labels.append(label)
        raw_labels = raw_labels[:MAX_TOTAL_FACETS]

        used_ids: set[str] = set()
        facets: list[FacetPlan] = []
        for label in raw_labels:
            base_id = facet_slug(label)
            fid, suffix = base_id, 2
            while fid in used_ids:
                fid, suffix = f"{base_id[:44]}_{suffix}", suffix + 1
            used_ids.add(fid)

            local_ids = _match_local_sources(
                facet_id=fid,
                facet_label=label,
                subject=subject,
                subject_terms=subject_terms,
                docs=docs,
                datasets=datasets,
                cutoff=cutoff,
            )
            ctx.observed_ids.update(local_ids)
            is_covered = (
                fid in covered_normalized
                or label.lower() in covered_normalized
                or len(local_ids) >= self.min_local_sources
            )
            facets.append(
                FacetPlan(
                    facet_id=fid,
                    label=label,
                    search_query=build_facet_query(subject, label),
                    status="covered_locally" if is_covered else "pending",
                    local_source_ids=local_ids,
                )
            )

        plan = ResearchPlan(
            pack_id=pack.pack_id,
            subject=subject,
            facets=facets,
            suggested_transforms=list(pack.suggested_transforms),
        )
        if self.bus is not None and ctx.run_id is not None:
            payload = ResearchPlanReadyPayload(
                pack_id=plan.pack_id,
                subject=plan.subject,
                facets=[
                    ResearchPlanFacetPayload(
                        facet_id=f.facet_id,
                        label=f.label,
                        search_query=f.search_query,
                        status=f.status,
                    )
                    for f in plan.facets
                ],
            )
            await self.bus.publish(ctx.run_id, "research_plan_ready", payload)
        return plan

    async def execute(
        self, plan: ResearchPlan, ctx: PluginContext
    ) -> ResearchExecutionResult:
        """Fetch uncovered facets in parallel (semaphore-bounded) and build comparison Parquet."""
        run_id = ctx.run_id or new_id("plan")
        pending = [f for f in plan.facets if f.status == "pending"][: self.max_facets_per_run]
        if not pending:
            return ResearchExecutionResult(plan=plan)

        if not ctx.web_search_effective:
            outcomes: list[FacetOutcome] = []
            for facet in pending:
                facet.status = "skipped"
                outcome = FacetOutcome(facet_id=facet.facet_id, status="skipped")
                outcomes.append(outcome)
                await self._emit_facet_completed(ctx, outcome)
            return ResearchExecutionResult(plan=plan, outcomes=outcomes)

        provider = await select_search_provider(ctx)
        if provider is None:
            outcomes = []
            for facet in pending:
                facet.status = "skipped"
                outcome = FacetOutcome(facet_id=facet.facet_id, status="skipped")
                outcomes.append(outcome)
                await self._emit_facet_completed(ctx, outcome)
            return ResearchExecutionResult(plan=plan, outcomes=outcomes)

        semaphore = asyncio.Semaphore(self.max_concurrency)
        seen_urls: set[str] = set()
        organizer = WebOrganizer(max_urls=self.max_urls_per_facet)

        async def run_facet(facet: FacetPlan) -> tuple[FacetOutcome, list[Document]]:
            async with semaphore:
                outcome, docs = await self._execute_one_facet(
                    run_id=run_id,
                    facet=facet,
                    ctx=ctx,
                    provider=provider,
                    organizer=organizer,
                    seen_urls=seen_urls,
                )
                facet.status = outcome.status
                await self._emit_facet_completed(ctx, outcome)
                return outcome, docs

        results = await asyncio.gather(*(run_facet(f) for f in pending))
        outcomes = [outcome for outcome, _ in results]
        by_id: dict[str, Document] = {}
        for _, docs in results:
            for doc in docs:
                by_id.setdefault(doc.id, doc)
        all_docs = list(by_id.values())

        comparison_table: ExtractedTableInfo | None = None
        if all_docs:
            entries = [
                (doc, await _read_html_blob_if_needed(doc, ctx)) for doc in all_docs
            ]
            rows = extract_structured_rows(entries)
            if rows:
                comparison_table = await materialize_extracted_table(
                    run_id,
                    rows,
                    ctx,
                    prefix="research_compare",
                    extra_metadata={
                        "research_compare": True,
                        "pack_id": plan.pack_id,
                        "subject": plan.subject,
                    },
                )

        return ResearchExecutionResult(
            plan=plan,
            outcomes=outcomes,
            documents=all_docs,
            comparison_table=comparison_table,
        )

    async def plan_and_execute(
        self,
        query: str,
        ctx: PluginContext,
        *,
        packs: Sequence[ResearchPack] | None = None,
        covered_facets: Collection[str] | None = None,
        ontology_labels: Collection[str] | None = None,
        extra_facets: Sequence[str] | None = None,
    ) -> ResearchExecutionResult:
        """Convenience wrapper executing `plan()` followed by `execute()`."""
        plan = await self.plan(
            query,
            ctx,
            packs=packs,
            covered_facets=covered_facets,
            ontology_labels=ontology_labels,
            extra_facets=extra_facets,
        )
        return await self.execute(plan, ctx)

    async def _execute_one_facet(
        self,
        *,
        run_id: str,
        facet: FacetPlan,
        ctx: PluginContext,
        provider: Any,
        organizer: WebOrganizer,
        seen_urls: set[str],
    ) -> tuple[FacetOutcome, list[Document]]:
        minimized = minimize_query(facet.search_query, ctx.private_terms)
        if minimized.query is None:
            return FacetOutcome(facet_id=facet.facet_id, status="skipped"), []
        try:
            search_results = await search_with_telemetry(
                ctx, provider, minimized.query, self.max_urls_per_facet
            )
        except (ValueError, httpx.HTTPError, TimeoutError) as exc:
            log.warning(
                "research_planner search failed for facet %s (%s: %s)",
                facet.facet_id,
                source_exception_outcome(exc),
                type(exc).__name__,
            )
            return (
                FacetOutcome(
                    facet_id=facet.facet_id,
                    status="failed",
                    error=type(exc).__name__,
                ),
                [],
            )

        leads: list[dict[str, str]] = []
        for item in search_results:
            if not item.url.startswith(("http://", "https://")) or item.url in seen_urls:
                continue
            seen_urls.add(item.url)
            leads.append({"title": item.title, "url": item.url})
            if len(leads) >= self.max_urls_per_facet:
                break

        if not leads:
            return FacetOutcome(facet_id=facet.facet_id, status="completed"), []

        facet_plan = RoutingPlan(
            intents=["external"],
            candidates=[],
            plan_text="{}",
            leads=leads,
            data_coverage="MISSING",
        )
        try:
            organized = await organizer.organize(
                run_id=run_id,
                prompt=facet.search_query,
                plan=facet_plan,
                ctx=ctx,
                facet_id=facet.facet_id,
                extract_table=False,
            )
        except Exception as exc:
            log.warning(
                "research_planner organize failed for facet %s (%s)",
                facet.facet_id,
                type(exc).__name__,
            )
            return (
                FacetOutcome(
                    facet_id=facet.facet_id,
                    status="failed",
                    error=type(exc).__name__,
                ),
                [],
            )

        status: FacetOutcomeStatus = (
            "blocked"
            if not organized.documents and organized.blocked_count > 0
            else "completed"
        )
        return (
            FacetOutcome(
                facet_id=facet.facet_id,
                status=status,
                doc_ids=[d.id for d in organized.documents],
                blocked_count=organized.blocked_count,
            ),
            organized.documents,
        )

    async def _emit_facet_completed(self, ctx: PluginContext, outcome: FacetOutcome) -> None:
        if self.bus is None or ctx.run_id is None:
            return
        payload = FacetCompletedPayload(
            facet_id=outcome.facet_id,
            sources_added=len(outcome.doc_ids),
            status=outcome.status,
        )
        await self.bus.publish(ctx.run_id, "facet_completed", payload)

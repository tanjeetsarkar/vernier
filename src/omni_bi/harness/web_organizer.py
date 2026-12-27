"""Search-first web organizer: auto-acquire public pages, index Silver docs, extract tables.

Runs as Stage 2 of the Vernier v1.0 harness when workspace `data_coverage` is `MISSING` or
`PARTIAL` and workspace public web search is opted in and configured. All fetches flow through
`AcquisitionPipeline` (egress + politeness + trafilatura), raw bytes land in immutable Bronze
`BlobStore`, readable pages index into Silver documents (FTS5 + best-effort `sqlite-vec`), and
quantitative/comparative queries extract structured rows into an immutable Silver Parquet
snapshot (`web_extracted_<run_id>`) via `promote_to_silver()`.
"""

from __future__ import annotations

import json
import logging
import re
from time import monotonic
from typing import Any, Literal
from urllib.parse import urlparse

import httpx
from lxml import etree, html
from pydantic import BaseModel, Field

from omni_bi.harness.intents import WORD_RE
from omni_bi.harness.routing import RoutingPlan
from omni_bi.knowledge import persist_documents
from omni_bi.models import Dataset, Document, new_id, utcnow
from omni_bi.net.acquisition import AcquisitionError
from omni_bi.net.egress import EgressError
from omni_bi.net.extract import is_html
from omni_bi.net.search import (
    minimize_query,
    search_with_telemetry,
    select_search_provider,
    source_exception_outcome,
)
from omni_bi.pipeline.medallion import promote_to_silver
from omni_bi.pipeline.models import PipelineStage
from omni_bi.plugins.protocols import PluginContext
from omni_bi.source_acquisition import acquired_document, record_block
from omni_bi.store.duckdb_store import sanitize_table_name
from omni_bi.telemetry import SourceOutcome, domain_source_key, observe_source_call

log = logging.getLogger(__name__)

MAX_ORGANIZED_URLS = 5
MAX_EXTRACTED_ROWS = 200
MAX_EXTRACTED_COLS = 20
_RESERVED_COLS = frozenset({"source_title", "source_url", "doc_id"})
_COMPARATIVE_TERMS = frozenset(
    {
        "compare",
        "comparison",
        "comparative",
        "vs",
        "versus",
        "benchmark",
        "benchmarks",
        "pricing",
        "price",
        "prices",
        "cost",
        "costs",
        "rank",
        "ranking",
        "difference",
        "differences",
        "cheaper",
        "faster",
        "better",
        "hourly",
        "rate",
        "rates",
    }
)
_MD_SEP_RE = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)+\|?\s*$")
_PLAIN_NUM_RE = re.compile(r"^-?\d{1,3}(?:,\d{3})*(?:\.\d+)?$|^-?\d+(?:\.\d+)?$")
_METRIC_SENTENCE_RE = re.compile(
    r"(?:^|[.;\n])\s*([A-Za-z][A-Za-z0-9 &/()'-]{1,55}?)\s*"
    r"(?::|\bis\b|\bwas\b|\bat\b|\bcosts?\b|\bcharges?\b|\bpriced at\b|"
    r"\breached\b|\bgrew\b|\bdropped\b|\bfell\b|\brose\b|\baverages?\b|\baveraged\b)\s*"
    r"(\$|€|£)?\s*(-?\d[\d,]*(?:\.\d+)?)\s*"
    r"(%|billion|million|thousand|bn|mn|per\s+(?:hour|hr|month|mo|year|yr|unit|token|gb)|"
    r"/(?:hr|hour|mo|month|yr|year|gb|token))?",
    re.IGNORECASE,
)


class ExtractedTableInfo(BaseModel):
    dataset_id: str
    table_name: str
    row_count: int
    columns: list[dict[str, str]]
    silver_snapshot_path: str


class OrganizedWebEvidence(BaseModel):
    coverage: Literal["MISSING", "PARTIAL"]
    documents: list[Document] = Field(default_factory=list)
    blocked_count: int = 0
    extracted_table: ExtractedTableInfo | None = None
    doc_snippets: list[dict[str, Any]] = Field(default_factory=list)

    def event_payload(self) -> dict[str, Any]:
        """Safe, redacted SSE payload for `data_organized` (no raw HTML or prompts)."""
        return {
            "coverage": self.coverage,
            "source_count": len(self.documents),
            "doc_ids": [d.id for d in self.documents],
            "sources": [
                {
                    "doc_id": d.id,
                    "title": d.title[:160],
                    "domain": urlparse(d.source_uri).hostname or "",
                }
                for d in self.documents
            ],
            "blocked_count": self.blocked_count,
            "extracted_table": (
                self.extracted_table.model_dump() if self.extracted_table else None
            ),
        }


def is_quantitative_or_comparative(prompt: str, intents: list[str]) -> bool:
    if "quantitative" in intents:
        return True
    words = set(WORD_RE.findall(prompt.lower()))
    return bool(words & _COMPARATIVE_TERMS)


def _clean_key(raw: str, used: set[str], fallback_idx: int) -> str:
    key = re.sub(r"[^a-z0-9]+", "_", raw.lower()).strip("_") or f"col_{fallback_idx}"
    if key[0].isdigit():
        key = f"col_{key}"
    if key in _RESERVED_COLS:
        key = f"col_{key}"
    candidate, n = key, 2
    while candidate in used:
        candidate, n = f"{key}_{n}", n + 1
    used.add(candidate)
    return candidate


def _parse_cell(raw: str) -> str | int | float:
    text = " ".join(raw.split()).strip()
    if _PLAIN_NUM_RE.match(text):
        stripped = text.replace(",", "")
        try:
            return float(stripped) if "." in stripped else int(stripped)
        except ValueError:
            return text
    return text


def _split_md_row(line: str) -> list[str]:
    trimmed = line.strip()
    if trimmed.startswith("|"):
        trimmed = trimmed[1:]
    if trimmed.endswith("|"):
        trimmed = trimmed[:-1]
    return [cell.strip() for cell in trimmed.split("|")]


def _extract_markdown_tables(doc: Document) -> list[dict[str, Any]]:
    lines = doc.content_md.splitlines()
    rows: list[dict[str, Any]] = []
    i = 0
    while i + 1 < len(lines) and len(rows) < MAX_EXTRACTED_ROWS:
        if "|" in lines[i] and _MD_SEP_RE.match(lines[i + 1]):
            raw_headers = _split_md_row(lines[i])
            if len(raw_headers) < 2:
                i += 1
                continue
            used: set[str] = set()
            headers = [_clean_key(h, used, idx + 1) for idx, h in enumerate(raw_headers)]
            i += 2
            while i < len(lines) and "|" in lines[i] and lines[i].strip():
                if len(rows) >= MAX_EXTRACTED_ROWS:
                    break
                cells = _split_md_row(lines[i])
                if any(c.strip() for c in cells):
                    padded = cells[: len(headers)] + [""] * max(0, len(headers) - len(cells))
                    row: dict[str, Any] = {
                        headers[j]: _parse_cell(padded[j])
                        for j in range(min(len(headers), MAX_EXTRACTED_COLS))
                    }
                    row.update(
                        {
                            "source_title": doc.title[:160],
                            "source_url": doc.source_uri,
                            "doc_id": doc.id,
                        }
                    )
                    rows.append(row)
                i += 1
            continue
        i += 1
    return rows


def _extract_html_tables(doc: Document, raw_html: str) -> list[dict[str, Any]]:
    if not raw_html.strip():
        return []
    try:
        root = html.fromstring(raw_html)
    except (etree.LxmlError, ValueError):
        return []
    rows: list[dict[str, Any]] = []
    for table in root.xpath(".//table"):
        trs = table.xpath(".//tr")
        if len(trs) < 2:
            continue
        header_cells = trs[0].xpath("./th|./td")
        if len(header_cells) < 2:
            continue
        used: set[str] = set()
        headers = [
            _clean_key(" ".join(cell.text_content().split()), used, idx + 1)
            for idx, cell in enumerate(header_cells[:MAX_EXTRACTED_COLS])
        ]
        for tr in trs[1:]:
            if len(rows) >= MAX_EXTRACTED_ROWS:
                return rows
            cells = tr.xpath("./td|./th")
            texts = [" ".join(c.text_content().split()) for c in cells[: len(headers)]]
            if not any(texts):
                continue
            padded = texts + [""] * max(0, len(headers) - len(texts))
            row: dict[str, Any] = {
                headers[j]: _parse_cell(padded[j]) for j in range(len(headers))
            }
            row.update(
                {
                    "source_title": doc.title[:160],
                    "source_url": doc.source_uri,
                    "doc_id": doc.id,
                }
            )
            rows.append(row)
    return rows


def _extract_metric_sentences(doc: Document) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for match in _METRIC_SENTENCE_RE.finditer(doc.content_md):
        if len(rows) >= MAX_EXTRACTED_ROWS:
            break
        label = " ".join(match.group(1).split()).strip()
        currency = (match.group(2) or "").strip()
        num_raw = match.group(3).replace(",", "")
        unit_tail = " ".join((match.group(4) or "").split()).strip()
        if not label or len(label) < 2:
            continue
        try:
            value = float(num_raw)
        except ValueError:
            continue
        unit = f"{currency}{unit_tail}".strip() if (currency or unit_tail) else ""
        rows.append(
            {
                "label": label[:80],
                "value": value,
                "unit": unit[:40],
                "raw_text": " ".join(match.group(0).split()).lstrip(".; ")[:240],
                "source_title": doc.title[:160],
                "source_url": doc.source_uri,
                "doc_id": doc.id,
            }
        )
    return rows


def extract_structured_rows(
    entries: list[tuple[Document, str]],
) -> list[dict[str, Any]]:
    """Deterministically extract structured comparison/metric rows from acquired pages."""
    table_rows: list[dict[str, Any]] = []
    for doc, raw_html in entries:
        found = _extract_markdown_tables(doc)
        if not found and raw_html:
            found = _extract_html_tables(doc, raw_html)
        table_rows.extend(found)
        if len(table_rows) >= MAX_EXTRACTED_ROWS:
            return table_rows[:MAX_EXTRACTED_ROWS]
    if table_rows:
        return table_rows[:MAX_EXTRACTED_ROWS]
    metric_rows: list[dict[str, Any]] = []
    for doc, _ in entries:
        metric_rows.extend(_extract_metric_sentences(doc))
        if len(metric_rows) >= MAX_EXTRACTED_ROWS:
            break
    return metric_rows[:MAX_EXTRACTED_ROWS]


async def materialize_extracted_table(
    run_id: str,
    rows: list[dict[str, Any]],
    ctx: PluginContext,
    *,
    prefix: str = "web_extracted",
    extra_metadata: dict[str, Any] | None = None,
) -> ExtractedTableInfo | None:
    """Promote extracted web rows to an immutable Silver Parquet snapshot and register Dataset."""
    base = sanitize_table_name(f"{prefix}_{run_id}")
    table_name, n = base, 2
    while await ctx.store.get_dataset_by_name(table_name) is not None:
        suffix = f"_{n}"
        table_name, n = f"{base[: max(1, 63 - len(suffix))]}{suffix}", n + 1
    ds_id = new_id("ds")
    raw_bytes = json.dumps(rows, ensure_ascii=False, default=str).encode("utf-8")
    promoted = await promote_to_silver(
        raw_bytes=raw_bytes,
        fmt="json",
        dataset_id=ds_id,
        source_id=ds_id,
        project_id=ctx.project_id,
        blobs=ctx.blobs,
        silver_dir=ctx.settings.silver_dir,
        store=ctx.store,
    )
    if (
        promoted.pipeline_run.stage == PipelineStage.FAILED
        or promoted.silver_snapshot_path is None
    ):
        log.warning(
            "%s table failed quality gate: %s",
            prefix,
            promoted.pipeline_run.error_message,
        )
        return None
    metadata: dict[str, Any] = {
        "format": "json",
        "web_extracted": True,
        "ephemeral_run_id": run_id,
        "pipeline_run_id": promoted.pipeline_run.run_id,
        "pipeline_stage": str(promoted.pipeline_run.stage),
    }
    if extra_metadata:
        metadata.update(extra_metadata)
    dataset = Dataset(
        id=ds_id,
        name=table_name,
        source_plugin="web_organizer",
        source_uri=f"{prefix}://{run_id}",
        blob_hash=promoted.bronze_hash,
        row_count=promoted.row_count,
        columns=promoted.columns,
        ingested_at=utcnow(),
        active_snapshot_path=(
            promoted.pipeline_run.silver_snapshot_path or str(promoted.silver_snapshot_path)
        ),
        metadata=metadata,
    )
    await ctx.store.add_dataset(dataset, project_id=ctx.project_id)
    ctx.observed_ids.add(ds_id)
    return ExtractedTableInfo(
        dataset_id=ds_id,
        table_name=table_name,
        row_count=promoted.row_count,
        columns=[{"name": c.name, "dtype": c.dtype} for c in promoted.columns],
        silver_snapshot_path=str(promoted.silver_snapshot_path),
    )


class WebOrganizer:
    """Acquires, organizes, and optionally tabulates public web evidence for a run."""

    def __init__(self, max_urls: int = MAX_ORGANIZED_URLS) -> None:
        self.max_urls = max_urls

    async def organize(
        self,
        *,
        run_id: str,
        prompt: str,
        plan: RoutingPlan,
        ctx: PluginContext,
        facet_id: str | None = None,
        extract_table: bool = True,
    ) -> OrganizedWebEvidence:
        if plan.data_coverage == "SUFFICIENT" or not ctx.web_search_effective:
            return OrganizedWebEvidence(
                coverage="PARTIAL" if plan.data_coverage != "MISSING" else "MISSING"
            )

        urls = await self._select_urls(prompt, plan, ctx)
        ctx.observed_urls |= set(urls)

        entries: list[tuple[Document, str]] = []
        blocked_count = 0
        for url in urls:
            outcome_pair, was_blocked = await self._fetch_and_index(
                url, ctx, facet_id=facet_id
            )
            if was_blocked:
                blocked_count += 1
            elif outcome_pair is not None:
                entries.append(outcome_pair)

        docs = [doc for doc, _ in entries]
        snippets = [
            {
                "doc_id": d.id,
                "title": d.title,
                "source_uri": d.source_uri,
                "snippet": d.content_md[:300],
            }
            for d in docs
        ]
        extracted: ExtractedTableInfo | None = None
        if extract_table and docs and is_quantitative_or_comparative(prompt, plan.intents):
            rows = extract_structured_rows(entries)
            if rows:
                extracted = await materialize_extracted_table(run_id, rows, ctx)

        return OrganizedWebEvidence(
            coverage=plan.data_coverage,
            documents=docs,
            blocked_count=blocked_count,
            extracted_table=extracted,
            doc_snippets=snippets,
        )

    async def _select_urls(
        self, prompt: str, plan: RoutingPlan, ctx: PluginContext
    ) -> list[str]:
        candidates = [
            str(lead.get("url") or "")
            for lead in plan.leads
            if str(lead.get("url") or "").startswith(("http://", "https://"))
        ]
        limit = min(self.max_urls, ctx.settings.web_search_max_results)
        if not candidates:
            minimized = minimize_query(prompt, ctx.private_terms)
            if minimized.query is None:
                return []
            provider = await select_search_provider(ctx)
            if provider is None:
                return []
            try:
                results = await search_with_telemetry(ctx, provider, minimized.query, limit)
            except (ValueError, httpx.HTTPError, TimeoutError) as exc:
                log.warning(
                    "web_organizer search failed (%s: %s)",
                    source_exception_outcome(exc),
                    type(exc).__name__,
                )
                return []
            candidates = [
                r.url for r in results if r.url.startswith(("http://", "https://"))
            ]
        return list(dict.fromkeys(candidates))[:limit]

    async def _fetch_and_index(
        self, url: str, ctx: PluginContext, *, facet_id: str | None = None
    ) -> tuple[tuple[Document, str] | None, bool]:
        started = monotonic()
        key = domain_source_key(url)
        outcome: SourceOutcome = "failure"
        try:
            try:
                result = await ctx.acquisition.acquire(url)
            except EgressError as exc:
                outcome = "blocked"
                log.info("web_organizer blocked by egress policy: %s", exc)
                return None, True
            except AcquisitionError as exc:
                log.info("web_organizer acquisition failed: %s", exc)
                return None, False
            key = domain_source_key(result.snapshot.url) or key
            if result.blocked:
                outcome = "blocked"
                await record_block(ctx, url, result)
                return None, True
            if not result.text.strip():
                return None, False
            doc = await acquired_document(ctx, result, "web_organizer")
            if facet_id is not None:
                doc = doc.model_copy(update={"metadata": {**doc.metadata, "facet_id": facet_id}})
            inserted, _, _ = await persist_documents(ctx, [doc])
            stored = (
                inserted[0]
                if inserted
                else await ctx.store.get_document_by_hash(
                    doc.content_hash, project_id=ctx.project_id
                )
            )
            if stored is None:
                return None, False
            ctx.observed_ids.add(stored.id)
            source_keys = {k for k in (key, ctx.search_lead_sources.get(url)) if k}
            if ctx.telemetry is not None and source_keys:
                try:
                    await ctx.telemetry.attach_source_evidence(
                        ctx.project_id, stored.id, source_keys
                    )
                except Exception as exc:
                    log.warning("source evidence attribution failed (%s)", type(exc).__name__)
            raw_html = result.snapshot.text if is_html(result.snapshot) else ""
            outcome = "success"
            return (stored, raw_html), False
        finally:
            await observe_source_call(
                ctx.telemetry, ctx.project_id, key, outcome, started, run_id=ctx.run_id
            )

"""Fact-Check Appendix and per-block Claim Provenance builders (project-scoped, read-only)."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field

from omni_bi.models import Decision, ExecutionProvenance
from omni_bi.redact import redact_text
from omni_bi.reports.models import BlockProvenanceResponse, LivingReport, ReportBlock

if TYPE_CHECKING:
    from omni_bi.plugins.protocols import PluginContext
    from omni_bi.services import Services


class FactCheckCitationEntry(BaseModel):
    citation_id: str
    kind: str  # dataset | document | visualization | decision | other
    title: str
    source_uri: str | None = None
    ingested_at: str | None = None
    published_at: str | None = None
    content_hash: str | None = None
    snapshot_id: str | None = None
    row_count: int | None = None
    page_count: int | None = None
    excerpt: str | None = None
    sections: list[str] = Field(default_factory=list)


class FactCheckQueryEntry(BaseModel):
    sql: str
    snapshot_id: str | None = None
    source_ids: list[str] = Field(default_factory=list)
    sections: list[str] = Field(default_factory=list)
    row_count: int | None = None


class FactCheckRunEntry(BaseModel):
    run_id: str
    version: int | None = None
    prompt: str = ""
    created_at: str | None = None
    rows_analyzed: int | None = None
    total_rows: int | None = None
    sampled: bool = False
    filters_applied: list[str] = Field(default_factory=list)
    uncertainty_flags: list[str] = Field(default_factory=list)


class FactCheckAppendix(BaseModel):
    """Structured verification appendix appended to PDF/DOCX/HTML/Markdown exports."""

    title: str = "Fact-Check Appendix"
    report_id: str | None = None
    version: int | None = None
    generated_at: str | None = None
    queries: list[FactCheckQueryEntry] = Field(default_factory=list)
    citations: list[FactCheckCitationEntry] = Field(default_factory=list)
    runs: list[FactCheckRunEntry] = Field(default_factory=list)
    uncertainty_flags: list[str] = Field(default_factory=list)
    latest_diff_summary: str | None = None


def _iso_or_none(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt is not None else None


def _safe_url(uri: str | None) -> str | None:
    if not uri:
        return None
    stripped = uri.strip()
    return stripped if stripped.startswith(("http://", "https://")) else None


def _extract_page_count(metadata: dict[str, Any]) -> int | None:
    for key in ("page_count", "pages", "num_pages"):
        raw = metadata.get(key)
        if isinstance(raw, int) and raw > 0:
            return raw
    return None


def _extract_page_hint(metadata: dict[str, Any]) -> str | None:
    raw = metadata.get("page") or metadata.get("page_number")
    if isinstance(raw, int) and raw > 0:
        return f"p.{raw}"
    return None


async def _collect_version_runs(
    services: Services, project_id: str, report: LivingReport
) -> dict[int, tuple[FactCheckRunEntry, ExecutionProvenance | None]]:
    """Map report version -> `(FactCheckRunEntry, ExecutionProvenance)` strictly in `project_id`."""
    versions = await services.store.list_report_versions(report.report_id)
    mapped: dict[int, tuple[FactCheckRunEntry, ExecutionProvenance | None]] = {}
    for summary in versions:
        if summary.version > report.version or not summary.run_id:
            continue
        run = await services.store.get_run(summary.run_id)
        if run is None or run.project_id != project_id:
            continue
        prov = run.provenance
        entry = FactCheckRunEntry(
            run_id=run.id,
            version=summary.version,
            prompt=redact_text(run.prompt, 300),
            created_at=_iso_or_none(run.created_at),
            rows_analyzed=prov.rows_analyzed if prov else None,
            total_rows=prov.total_rows if prov else None,
            sampled=bool(prov.sampled) if prov else False,
            filters_applied=list(prov.filters_applied) if prov else [],
            uncertainty_flags=list(prov.uncertainty_flags) if prov else [],
        )
        mapped[summary.version] = (entry, prov)
    return mapped


async def _preview_dataset_rows(
    services: Services,
    project_id: str,
    dataset_name: str,
    include_global: bool,
    limit: int = 5,
) -> tuple[list[str], list[list[Any]], str | None]:
    """Best-effort bounded read-only sample preview from the active Silver Parquet snapshot."""
    try:
        from omni_bi.store.duckdb_store import sanitize_table_name

        table = sanitize_table_name(dataset_name)
        ctx = services.context(project_id=project_id, include_global_knowledge=include_global)
        res = await ctx.analytics.execute_readonly_sql(
            f'SELECT * FROM "{table}" LIMIT {limit}',
            row_limit=limit,
            timeout_seconds=min(5.0, float(services.settings.sql_timeout_seconds)),
        )
        return list(res.columns), [list(r) for r in res.rows[:limit]], None
    except Exception as exc:
        return [], [], redact_text(f"{type(exc).__name__}: {exc}", 180)


async def build_block_provenance(
    services: Services,
    project_id: str,
    report: LivingReport,
    block: ReportBlock,
    *,
    include_sample_rows: bool = True,
) -> BlockProvenanceResponse:
    """Build detailed, project-scoped claim provenance for one `ReportBlock`."""
    project = await services.require_project(project_id)
    version_runs_map = await _collect_version_runs(services, project_id, report)

    # Prefer runs for `block.updated_in_version`, then any earlier run matching block source IDs.
    block_sids = set(block.source_ids)
    matched_runs: list[tuple[FactCheckRunEntry, ExecutionProvenance | None]] = []
    if block.updated_in_version in version_runs_map:
        matched_runs.append(version_runs_map[block.updated_in_version])
    for ver in sorted(version_runs_map.keys(), reverse=True):
        if ver == block.updated_in_version:
            continue
        entry, prov = version_runs_map[ver]
        if prov and block_sids and any(p.source_id in block_sids for p in prov.passages):
            matched_runs.append((entry, prov))

    passages_by_id: dict[str, dict[str, Any]] = {}
    sql_queries: list[str] = [
        redact_text(rv.backing_sql, 1200) for rv in block.rich_viz_specs if rv.backing_sql
    ]
    for _entry, prov in matched_runs:
        if prov is None:
            continue
        for q in prov.sql_queries:
            clean_q = redact_text(q, 1200)
            if clean_q:
                sql_queries.append(clean_q)
        for p in prov.passages:
            if block_sids and p.source_id not in block_sids:
                continue
            if p.source_id not in passages_by_id:
                passages_by_id[p.source_id] = {
                    "citation_index": p.citation_index,
                    "source_id": p.source_id,
                    "source_title": p.source_title,
                    "source_uri": _safe_url(p.source_uri) or p.source_uri,
                    "ingested_at": _iso_or_none(p.ingested_at),
                    "excerpt": p.excerpt,
                }

    # Include viz source_ids alongside block source_ids for complete dataset/doc resolution.
    all_sids = list(
        dict.fromkeys([*block.source_ids, *(sid for rv in block.rich_viz_specs for sid in rv.source_ids)])
    )
    snapshots: list[dict[str, Any]] = []
    documents: list[dict[str, Any]] = []
    for sid in all_sids:
        if sid.startswith("ds_"):
            ds = await services.store.get_dataset(sid, project_id=project_id)
            if ds is not None:
                cols: list[str] = [c.name for c in ds.columns]
                sample_rows: list[list[Any]] = []
                preview_error: str | None = None
                if include_sample_rows:
                    p_cols, sample_rows, preview_error = await _preview_dataset_rows(
                        services,
                        project_id,
                        ds.name,
                        project.include_global_knowledge,
                        limit=5,
                    )
                    if p_cols:
                        cols = p_cols
                snap_obj: dict[str, Any] = {
                    "dataset_id": ds.id,
                    "name": ds.name,
                    "snapshot_id": ds.active_snapshot_path,
                    "blob_hash": ds.blob_hash,
                    "row_count": ds.row_count,
                    "ingested_at": _iso_or_none(ds.ingested_at),
                    "columns": cols,
                    "sample_rows": sample_rows,
                }
                if preview_error:
                    snap_obj["preview_note"] = preview_error
                snapshots.append(snap_obj)
        elif sid.startswith("doc_"):
            doc = await services.store.get_document(sid, project_id=project_id)
            if doc is not None:
                excerpt = (
                    str(passages_by_id[doc.id]["excerpt"])
                    if doc.id in passages_by_id
                    else doc.content_md[:420]
                )
                documents.append(
                    {
                        "doc_id": doc.id,
                        "title": doc.title,
                        "source_uri": doc.source_uri,
                        "archived_url": _safe_url(doc.source_uri),
                        "ingested_at": _iso_or_none(doc.ingested_at),
                        "published_at": _iso_or_none(doc.published_at),
                        "content_hash": doc.content_hash,
                        "page_count": _extract_page_count(doc.metadata),
                        "page_hint": _extract_page_hint(doc.metadata),
                        "excerpt": excerpt,
                    }
                )

    rich_viz_backing = [
        {
            "viz_id": rv.viz_id,
            "viz_type": rv.viz_type,
            "title": rv.title,
            "backing_sql": rv.backing_sql,
            "snapshot_id": rv.snapshot_id,
            "source_ids": list(rv.source_ids),
            "row_count": len(rv.data),
        }
        for rv in block.rich_viz_specs
    ]
    return BlockProvenanceResponse(
        block_id=block.block_id,
        slot_id=block.slot_id,
        title=block.title,
        source_ids=all_sids,
        sql_queries=list(dict.fromkeys(sql_queries)),
        snapshots=snapshots,
        documents=documents,
        rich_viz_backing=rich_viz_backing,
        passages=list(passages_by_id.values()),
        version_runs=[entry.model_dump(mode="json") for entry, _ in matched_runs],
    )


async def build_fact_check_appendix(
    services: Services, project_id: str, report: LivingReport
) -> FactCheckAppendix:
    """Aggregate complete Fact-Check Appendix entries across an exported `LivingReport`."""
    version_runs_map = await _collect_version_runs(services, project_id, report)
    ordered_runs = [
        version_runs_map[v] for v in sorted(version_runs_map.keys())
    ]

    queries_map: dict[str, FactCheckQueryEntry] = {}
    citations_map: dict[str, FactCheckCitationEntry] = {}
    flags: list[str] = []

    def add_query(
        sql: str,
        *,
        snapshot_id: str | None = None,
        source_ids: list[str] | None = None,
        section: str | None = None,
        row_count: int | None = None,
    ) -> None:
        clean = redact_text(sql.strip(), 1500)
        if not clean:
            return
        cur = queries_map.get(clean)
        if cur is None:
            queries_map[clean] = FactCheckQueryEntry(
                sql=clean,
                snapshot_id=snapshot_id,
                source_ids=list(dict.fromkeys(source_ids or [])),
                sections=[section] if section else [],
                row_count=row_count,
            )
            return
        if not cur.snapshot_id and snapshot_id:
            cur.snapshot_id = snapshot_id
        for sid in source_ids or []:
            if sid not in cur.source_ids:
                cur.source_ids.append(sid)
        if section and section not in cur.sections:
            cur.sections.append(section)
        if cur.row_count is None and row_count is not None:
            cur.row_count = row_count

    passage_excerpts: dict[str, str] = {}
    for run_entry, prov in ordered_runs:
        for fl in run_entry.uncertainty_flags:
            if fl not in flags:
                flags.append(fl)
        if prov is None:
            continue
        for p in prov.passages:
            if p.source_id not in passage_excerpts and p.excerpt:
                passage_excerpts[p.source_id] = p.excerpt
        for q in prov.sql_queries:
            add_query(q, source_ids=[p.source_id for p in prov.passages if p.source_id.startswith("ds_")])

    # Collect per-block citations and chart backing SQL / snapshot IDs.
    sections_by_sid: dict[str, list[str]] = {}
    for block in sorted(report.blocks, key=lambda b: b.order):
        sec_label = block.title
        for sid in block.source_ids:
            sections_by_sid.setdefault(sid, [])
            if sec_label not in sections_by_sid[sid]:
                sections_by_sid[sid].append(sec_label)
        for rv in block.rich_viz_specs:
            for sid in rv.source_ids:
                sections_by_sid.setdefault(sid, [])
                if sec_label not in sections_by_sid[sid]:
                    sections_by_sid[sid].append(sec_label)
            if rv.backing_sql:
                add_query(
                    rv.backing_sql,
                    snapshot_id=rv.snapshot_id,
                    source_ids=list(rv.source_ids),
                    section=f"{sec_label} · {rv.title}",
                    row_count=len(rv.data) if rv.data else None,
                )

    for sid, secs in sections_by_sid.items():
        if sid.startswith("ds_"):
            ds = await services.store.get_dataset(sid, project_id=project_id)
            if ds is None:
                continue
            citations_map[sid] = FactCheckCitationEntry(
                citation_id=ds.id,
                kind="dataset",
                title=ds.name,
                source_uri=ds.source_uri,
                ingested_at=_iso_or_none(ds.ingested_at),
                content_hash=ds.blob_hash,
                snapshot_id=ds.active_snapshot_path,
                row_count=ds.row_count,
                excerpt=passage_excerpts.get(sid),
                sections=secs,
            )
        elif sid.startswith("doc_"):
            doc = await services.store.get_document(sid, project_id=project_id)
            if doc is None:
                continue
            page_hint = _extract_page_hint(doc.metadata)
            raw_excerpt = passage_excerpts.get(sid) or doc.content_md[:360]
            excerpt = f"[{page_hint}] {raw_excerpt}" if page_hint else raw_excerpt
            citations_map[sid] = FactCheckCitationEntry(
                citation_id=doc.id,
                kind="document",
                title=doc.title,
                source_uri=doc.source_uri,
                ingested_at=_iso_or_none(doc.ingested_at),
                published_at=_iso_or_none(doc.published_at),
                content_hash=doc.content_hash,
                page_count=_extract_page_count(doc.metadata),
                excerpt=excerpt,
                sections=secs,
            )
        elif sid.startswith("viz_"):
            view = await services.store.get_view(sid, project_id=project_id)
            if view is None:
                continue
            citations_map[sid] = FactCheckCitationEntry(
                citation_id=view.id,
                kind="visualization",
                title=view.title,
                ingested_at=_iso_or_none(view.created_at),
                sections=secs,
            )
        elif sid.startswith("dec_"):
            dec = await services.store.get_decision(sid)
            if dec is None or dec.project_id != project_id:
                continue
            citations_map[sid] = FactCheckCitationEntry(
                citation_id=dec.id,
                kind="decision",
                title=dec.title,
                ingested_at=_iso_or_none(dec.created_at),
                sections=secs,
            )

    # Also ensure every SQL snapshot_id appearing in queries is represented even if not in block.source_ids.
    diffs = await services.store.list_report_version_diffs(report.report_id, limit=5)
    latest_diff = next((d for d in diffs if d.to_version == report.version), diffs[0] if diffs else None)

    return FactCheckAppendix(
        report_id=report.report_id,
        version=report.version,
        generated_at=_iso_or_none(report.updated_at),
        queries=list(queries_map.values()),
        citations=list(citations_map.values()),
        runs=[entry for entry, _ in ordered_runs],
        uncertainty_flags=flags,
        latest_diff_summary=latest_diff.summary if latest_diff else None,
    )


async def build_decision_fact_check_appendix(
    ctx: PluginContext, decision: Decision
) -> FactCheckAppendix:
    """Build a structured `FactCheckAppendix` for the HITL `export_report` decision action."""
    queries: list[FactCheckQueryEntry] = []
    citations: list[FactCheckCitationEntry] = []
    runs: list[FactCheckRunEntry] = []
    flags: list[str] = []
    excerpts: dict[str, str] = {}

    run = await ctx.store.get_run(decision.run_id)
    if run is not None and run.project_id == ctx.project_id:
        prov = run.provenance
        if prov is not None:
            flags = list(prov.uncertainty_flags)
            for p in prov.passages:
                if p.source_id not in excerpts and p.excerpt:
                    excerpts[p.source_id] = p.excerpt
            for q in prov.sql_queries:
                queries.append(
                    FactCheckQueryEntry(
                        sql=redact_text(q, 1500),
                        source_ids=[p.source_id for p in prov.passages if p.source_id.startswith("ds_")],
                        sections=["Decision Analysis"],
                    )
                )
        runs.append(
            FactCheckRunEntry(
                run_id=run.id,
                prompt=redact_text(run.prompt, 300),
                created_at=_iso_or_none(run.created_at),
                rows_analyzed=prov.rows_analyzed if prov else None,
                total_rows=prov.total_rows if prov else None,
                sampled=bool(prov.sampled) if prov else False,
                filters_applied=list(prov.filters_applied) if prov else [],
                uncertainty_flags=flags,
            )
        )

    for eid in dict.fromkeys(decision.evidence_ids):
        if eid.startswith("ds_"):
            ds = await ctx.store.get_dataset(eid, project_id=ctx.project_id)
            if ds is not None:
                citations.append(
                    FactCheckCitationEntry(
                        citation_id=ds.id,
                        kind="dataset",
                        title=ds.name,
                        source_uri=ds.source_uri,
                        ingested_at=_iso_or_none(ds.ingested_at),
                        content_hash=ds.blob_hash,
                        snapshot_id=ds.active_snapshot_path,
                        row_count=ds.row_count,
                        excerpt=excerpts.get(eid),
                        sections=["Decision Evidence"],
                    )
                )
        elif eid.startswith("doc_"):
            doc = await ctx.store.get_document(eid, project_id=ctx.project_id)
            if doc is not None:
                citations.append(
                    FactCheckCitationEntry(
                        citation_id=doc.id,
                        kind="document",
                        title=doc.title,
                        source_uri=doc.source_uri,
                        ingested_at=_iso_or_none(doc.ingested_at),
                        published_at=_iso_or_none(doc.published_at),
                        content_hash=doc.content_hash,
                        page_count=_extract_page_count(doc.metadata),
                        excerpt=excerpts.get(eid) or doc.content_md[:360],
                        sections=["Decision Evidence"],
                    )
                )
        elif eid.startswith("viz_"):
            view = await ctx.store.get_view(eid, project_id=ctx.project_id)
            if view is not None:
                citations.append(
                    FactCheckCitationEntry(
                        citation_id=view.id,
                        kind="visualization",
                        title=view.title,
                        ingested_at=_iso_or_none(view.created_at),
                        sections=["Decision Evidence"],
                    )
                )

    return FactCheckAppendix(
        title="Fact-Check Appendix",
        report_id=decision.id,
        generated_at=_iso_or_none(decision.created_at),
        queries=queries,
        citations=citations,
        runs=runs,
        uncertainty_flags=flags,
    )

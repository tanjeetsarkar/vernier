"""REST endpoints for versioned Living Multi-Block Reports, Blueprints, Diffs, and export."""

from __future__ import annotations

import asyncio
import re
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import ValidationError

from omni_bi.api.deps import ServicesDep
from omni_bi.models import utcnow
from omni_bi.reports.blueprints import (
    build_default_blueprint,
    infer_blueprint_from_existing_report,
    refresh_slot_summaries,
)
from omni_bi.reports.diff_engine import apply_locked_suggestion_to_report, compute_report_diff
from omni_bi.reports.exporters import export_report_docx, export_report_pdf
from omni_bi.reports.fact_check import build_block_provenance, build_fact_check_appendix
from omni_bi.reports.models import (
    BlockProvenanceResponse,
    LivingReport,
    ReportExportRequest,
    ReportVersionSummary,
)
from omni_bi.reports.patcher import export_report_html, export_report_markdown
from omni_bi.security.audit import record_audit_event
from omni_bi.security.auth import AuthPrincipal, get_current_principal
from omni_bi.security.rbac import require_role
from vernier_contracts.reports_v2 import (
    ReportBlueprint,
    ReportBlueprintUpdateRequest,
    ReportVersionDiff,
    SectionSlot,
)

router = APIRouter(tags=["reports"])


def _export_semaphore(services: ServicesDep) -> asyncio.Semaphore:
    sem = services.extras.get("export_semaphore")
    if not isinstance(sem, asyncio.Semaphore):
        sem = asyncio.Semaphore(services.settings.export_max_concurrency)
        services.extras["export_semaphore"] = sem
    return sem


def _safe_filename(title: str, version: int, ext: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:48] or "report"
    return f"{slug}-v{version}.{ext}"


async def _active_pack_for_project(
    services: ServicesDep, project_id: str, fallback_pack_id: str = "general"
) -> Any:
    prefs = await services.store.get_runtime_settings(f"project:{project_id}", "preferences")
    pack_id = str(prefs.get("active_pack_id") or fallback_pack_id)
    packs = await services.store.list_research_packs()
    pack = next((p for p in packs if p.pack_id == pack_id), None)
    if pack is None:
        return None
    bp_map = await services.store.get_runtime_settings("global", "pack_blueprints")
    raw_slots = bp_map.get(pack.pack_id)
    if isinstance(raw_slots, list) and raw_slots:
        return pack.model_copy(
            update={"blueprint_slots": [SectionSlot.model_validate(s) for s in raw_slots if isinstance(s, dict)]}
        )
    return pack


async def _load_or_init_blueprint(services: ServicesDep, project_id: str) -> tuple[ReportBlueprint, LivingReport | None]:
    latest = await services.store.get_latest_report(project_id)
    max_slots = services.runtime_config.effective_limits().max_report_slots
    stored = await services.store.get_report_blueprint(project_id)
    if stored is not None:
        return stored.model_copy(update={"max_slots": max_slots}), latest

    prefs = await services.store.get_runtime_settings(f"project:{project_id}", "preferences")
    if latest is None and isinstance(prefs.get("draft_blueprint"), dict):
        try:
            draft = ReportBlueprint.model_validate(prefs["draft_blueprint"])
            return draft.model_copy(update={"max_slots": max_slots}), None
        except ValidationError:
            pass

    pack = await _active_pack_for_project(
        services, project_id, latest.pack_id if latest is not None else "general"
    )
    if latest is not None:
        bp = infer_blueprint_from_existing_report(latest, pack, max_slots=max_slots)
        await services.store.save_report_blueprint(bp)
        return bp, latest

    project = await services.require_project(project_id)
    virtual_bp = build_default_blueprint(
        pack,
        report_id=f"pending_{project_id}",
        project_id=project_id,
        title=project.name,
        max_slots=max_slots,
    )
    return virtual_bp, None


@router.get("/projects/{project_id}/report", response_model=LivingReport)
async def get_project_report(
    project_id: str, services: ServicesDep, version: int | None = None
) -> LivingReport:
    await services.require_project(project_id)
    latest = await services.store.get_latest_report(project_id)
    if latest is None:
        raise HTTPException(404, "no living report for this project")
    if version is None or version == latest.version:
        return latest
    snapshot = await services.store.get_report_version(latest.report_id, version)
    if snapshot is None:
        raise HTTPException(404, f"report version {version} not found")
    return snapshot


@router.get("/projects/{project_id}/report/blueprint", response_model=ReportBlueprint)
async def get_project_report_blueprint(
    project_id: str, services: ServicesDep
) -> ReportBlueprint:
    """Return canonical `ReportBlueprint` (auto-initializing from active Research Pack if absent)."""
    await services.require_project(project_id)
    bp, _ = await _load_or_init_blueprint(services, project_id)
    return bp


@router.put("/projects/{project_id}/report/blueprint", response_model=ReportBlueprint)
async def update_project_report_blueprint(
    project_id: str,
    body: ReportBlueprintUpdateRequest,
    services: ServicesDep,
    principal: Annotated[AuthPrincipal, Depends(require_role("analyst"))],
) -> ReportBlueprint:
    """Reorder, rename, lock/unlock, pin chart types, or add/remove blueprint slots."""
    await services.require_project(project_id)
    current, latest = await _load_or_init_blueprint(services, project_id)
    cap = services.runtime_config.effective_limits().max_report_slots
    effective_max = min(body.max_slots, cap) if body.max_slots is not None else cap
    if len(body.slots) > effective_max:
        raise HTTPException(
            422,
            f"blueprint has {len(body.slots)} slots, exceeding configured max_report_slots={effective_max}",
        )

    reindexed = [s.model_copy(update={"order": idx}) for idx, s in enumerate(body.slots)]
    now = utcnow()
    updated_bp = current.model_copy(
        update={
            "title": body.title or current.title,
            "max_slots": effective_max,
            "version": current.version + 1,
            "slots": reindexed,
            "evolution_log": [
                *current.evolution_log,
                {
                    "op": "manual_update",
                    "by": principal.subject,
                    "slot_count": len(reindexed),
                    "at": now.isoformat(),
                },
            ][-100:],
            "updated_at": now,
        }
    )

    if latest is None:
        await services.store.upsert_runtime_settings(
            f"project:{project_id}",
            "preferences",
            {"draft_blueprint": updated_bp.model_dump(mode="json")},
            updated_by=principal.subject,
        )
    else:
        from omni_bi.reports.reconciler import hydrate_blueprint_visuals

        onto_nodes = await services.store.list_ontology_nodes(project_id)
        onto_edges = await services.store.list_ontology_edges(project_id) if onto_nodes else []
        nodes_dicts = [n.model_dump(mode="json") for n in onto_nodes[:25]]
        edges_dicts = [e.model_dump(mode="json") for e in onto_edges[:30]]
        synced_report, updated_bp, changed_ids = hydrate_blueprint_visuals(
            latest,
            updated_bp,
            ontology_nodes=nodes_dicts,
            ontology_edges=edges_dicts,
            prune_unpinned=True,
            only_slot_ids=None,
            sync_locks=True,
        )
        synced_report = synced_report.model_copy(update={"updated_at": now})
        if changed_ids:
            await services.store.save_report_with_blueprint_and_diff(
                synced_report,
                updated_bp,
                None,
                changed_block_ids=changed_ids,
                patch_summary=[{"op": "blueprint_sync", "slot_count": len(reindexed)}],
            )
        else:
            await services.store.save_report_blueprint(updated_bp)

    await record_audit_event(
        services.store,
        action="config.updated",
        actor_id=principal.subject,
        actor_role=principal.role,
        target_type="report_blueprint",
        target_id=updated_bp.report_id,
        project_id=project_id,
        details={"version": updated_bp.version, "slot_count": len(updated_bp.slots)},
    )
    return updated_bp


@router.get("/projects/{project_id}/report/versions", response_model=list[ReportVersionSummary])
async def list_project_report_versions(
    project_id: str, services: ServicesDep
) -> list[ReportVersionSummary]:
    await services.require_project(project_id)
    latest = await services.store.get_latest_report(project_id)
    if latest is None:
        return []
    return await services.store.list_report_versions(latest.report_id)


@router.get("/projects/{project_id}/report/diffs", response_model=list[ReportVersionDiff])
async def list_project_report_diffs(
    project_id: str, services: ServicesDep, limit: int = 30
) -> list[ReportVersionDiff]:
    await services.require_project(project_id)
    latest = await services.store.get_latest_report(project_id)
    if latest is None:
        return []
    return await services.store.list_report_version_diffs(latest.report_id, limit=min(max(1, limit), 100))


@router.get("/projects/{project_id}/report/diff", response_model=ReportVersionDiff)
async def get_project_report_diff(
    project_id: str,
    services: ServicesDep,
    from_version: int | None = None,
    to_version: int | None = None,
) -> ReportVersionDiff:
    """Return structured 'What Changed & Why' diff between two report versions."""
    await services.require_project(project_id)
    latest = await services.store.get_latest_report(project_id)
    if latest is None:
        raise HTTPException(404, "no living report for this project")
    target_to = to_version if to_version is not None else latest.version
    target_from = from_version if from_version is not None else max(0, target_to - 1)
    stored = await services.store.get_report_version_diff(latest.report_id, target_from, target_to)
    if stored is not None:
        return stored

    after = (
        latest
        if target_to == latest.version
        else await services.store.get_report_version(latest.report_id, target_to)
    )
    if after is None:
        raise HTTPException(404, f"report version {target_to} not found")
    before = (
        None
        if target_from == 0
        else await services.store.get_report_version(latest.report_id, target_from)
    )
    if target_from > 0 and before is None:
        raise HTTPException(404, f"report version {target_from} not found")
    return compute_report_diff(before, after, trigger_reason="user_run")


@router.post(
    "/projects/{project_id}/report/diffs/{diff_id}/suggestions/{slot_id}/apply",
    response_model=LivingReport,
)
async def apply_locked_slot_suggestion(
    project_id: str,
    diff_id: str,
    slot_id: str,
    services: ServicesDep,
    principal: Annotated[AuthPrincipal, Depends(require_role("analyst"))],
) -> LivingReport:
    """Explicitly apply a staged `locked_suggestion` onto a locked report section."""
    await services.require_project(project_id)
    latest = await services.store.get_latest_report(project_id)
    if latest is None:
        raise HTTPException(404, "no living report for this project")
    diff = await services.store.get_report_version_diff_by_id(diff_id, project_id=project_id)
    if diff is None:
        raise HTTPException(404, "report diff not found")
    try:
        updated_report, applied_bd = apply_locked_suggestion_to_report(latest, diff, slot_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc

    bp, _ = await _load_or_init_blueprint(services, project_id)
    updated_bp = refresh_slot_summaries(bp, updated_report, updated_slot_ids=[slot_id])
    new_diff = compute_report_diff(
        latest,
        updated_report,
        trigger_reason="manual_edit",
        slot_reasons={slot_id: f"Applied staged suggestion by {principal.subject}."},
    )
    await services.store.save_report_with_blueprint_and_diff(
        updated_report,
        updated_bp,
        new_diff,
        changed_block_ids=[applied_bd.block_id],
        patch_summary=[{"op": "apply_locked_suggestion", "slot_id": slot_id}],
    )
    await services.store.update_diff_suggestion_status(diff_id, slot_id, "applied")
    await record_audit_event(
        services.store,
        action="config.updated",
        actor_id=principal.subject,
        actor_role=principal.role,
        target_type="report_locked_suggestion",
        target_id=f"{diff_id}:{slot_id}",
        project_id=project_id,
        details={"op": "apply", "new_version": updated_report.version},
    )
    return updated_report


@router.post(
    "/projects/{project_id}/report/diffs/{diff_id}/suggestions/{slot_id}/dismiss",
    response_model=ReportVersionDiff,
)
async def dismiss_locked_slot_suggestion(
    project_id: str,
    diff_id: str,
    slot_id: str,
    services: ServicesDep,
    principal: Annotated[AuthPrincipal, Depends(require_role("analyst"))],
) -> ReportVersionDiff:
    """Dismiss a pending `locked_suggestion` without altering the locked section."""
    del principal
    await services.require_project(project_id)
    existing = await services.store.get_report_version_diff_by_id(diff_id, project_id=project_id)
    if existing is None:
        raise HTTPException(404, "report diff not found")
    updated = await services.store.update_diff_suggestion_status(diff_id, slot_id, "dismissed")
    if updated is None:
        raise HTTPException(404, f"no locked suggestion for slot '{slot_id}'")
    return updated


@router.get(
    "/projects/{project_id}/report/blocks/{block_id}/provenance",
    response_model=BlockProvenanceResponse,
)
async def get_block_provenance(
    project_id: str, block_id: str, services: ServicesDep
) -> BlockProvenanceResponse:
    """Return exact SQL, Silver Parquet snapshots (+ sample rows), documents, and run lineage backing one block."""
    await services.require_project(project_id)
    latest = await services.store.get_latest_report(project_id)
    if latest is None:
        raise HTTPException(404, "no living report for this project")
    block = next((b for b in latest.blocks if b.block_id == block_id), None)
    if block is None:
        raise HTTPException(404, f"block '{block_id}' not found")
    return await build_block_provenance(
        services, project_id, latest, block, include_sample_rows=True
    )


@router.post("/projects/{project_id}/report/export")
async def export_project_report(
    project_id: str,
    body: ReportExportRequest,
    services: ServicesDep,
    principal: Annotated[AuthPrincipal, Depends(get_current_principal)],
) -> Response:
    await services.require_project(project_id)
    latest = await services.store.get_latest_report(project_id)
    if latest is None:
        raise HTTPException(404, "no living report for this project")
    report = (
        latest
        if body.version is None or body.version == latest.version
        else await services.store.get_report_version(latest.report_id, body.version)
    )
    if report is None:
        raise HTTPException(404, f"report version {body.version} not found")

    appendix = (
        await build_fact_check_appendix(services, project_id, report)
        if body.include_fact_check_appendix
        else None
    )
    max_rows = services.settings.export_max_chart_rows
    timeout_s = services.settings.export_timeout_seconds
    sem = _export_semaphore(services)

    try:
        async with sem:
            if body.format == "pdf":
                content: bytes | str = await asyncio.wait_for(
                    asyncio.to_thread(
                        export_report_pdf,
                        report,
                        appendix=appendix,
                        max_chart_rows=max_rows,
                    ),
                    timeout=timeout_s,
                )
                media_type = "application/pdf"
                ext = "pdf"
            elif body.format == "docx":
                content = await asyncio.wait_for(
                    asyncio.to_thread(
                        export_report_docx,
                        report,
                        appendix=appendix,
                        max_chart_rows=max_rows,
                    ),
                    timeout=timeout_s,
                )
                media_type = (
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
                )
                ext = "docx"
            elif body.format == "html":
                content = export_report_html(
                    report, appendix=appendix, max_chart_rows=max_rows
                )
                media_type = "text/html; charset=utf-8"
                ext = "html"
            else:
                content = export_report_markdown(report, appendix=appendix)
                media_type = "text/markdown; charset=utf-8"
                ext = "md"
    except TimeoutError as exc:
        raise HTTPException(
            504, f"report export timed out after {timeout_s:g}s"
        ) from exc

    await record_audit_event(
        services.store,
        action="report.exported",
        actor_id=principal.subject,
        actor_role=principal.role,
        target_type="living_report",
        target_id=report.report_id,
        project_id=project_id,
        details={
            "format": body.format,
            "version": report.version,
            "include_fact_check_appendix": body.include_fact_check_appendix,
        },
    )
    filename = _safe_filename(report.title, report.version, ext)
    return Response(
        content=content,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        },
    )

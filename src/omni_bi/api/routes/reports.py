"""REST endpoints for versioned Living Multi-Block Reports and Markdown/HTML export."""

from __future__ import annotations

import re

from fastapi import APIRouter, HTTPException, Response

from omni_bi.api.deps import ServicesDep
from omni_bi.reports.models import LivingReport, ReportExportRequest, ReportVersionSummary
from omni_bi.reports.patcher import export_report_html, export_report_markdown

router = APIRouter(tags=["reports"])


def _safe_filename(title: str, version: int, ext: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:48] or "report"
    return f"{slug}-v{version}.{ext}"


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


@router.get("/projects/{project_id}/report/versions", response_model=list[ReportVersionSummary])
async def list_project_report_versions(
    project_id: str, services: ServicesDep
) -> list[ReportVersionSummary]:
    await services.require_project(project_id)
    latest = await services.store.get_latest_report(project_id)
    if latest is None:
        return []
    return await services.store.list_report_versions(latest.report_id)


@router.post("/projects/{project_id}/report/export")
async def export_project_report(
    project_id: str, body: ReportExportRequest, services: ServicesDep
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
    if body.format == "html":
        content = export_report_html(report)
        media_type = "text/html; charset=utf-8"
        ext = "html"
    else:
        content = export_report_markdown(report)
        media_type = "text/markdown; charset=utf-8"
        ext = "md"
    filename = _safe_filename(report.title, report.version, ext)
    return Response(
        content=content,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )

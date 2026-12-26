"""Admin governance API: append-only audit log, usage/cost telemetry, and project budget pills."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Query
from fastapi.responses import PlainTextResponse

from omni_bi.api.deps import ProjectDep, ServicesDep
from omni_bi.security.audit import AuditEvent, format_audit_csv, format_audit_jsonl
from omni_bi.security.rbac import require_role
from omni_bi.telemetry_usage import (
    BudgetStatus,
    UsageSummary,
    check_project_budget,
    current_month_utc,
)

router = APIRouter(tags=["admin"])


@router.get(
    "/admin/audit",
    response_model=None,
    dependencies=[Depends(require_role("admin"))],
)
async def get_audit_log(
    services: ServicesDep,
    action: str | None = None,
    actor_id: str | None = None,
    project_id: str | None = None,
    since: str | None = None,
    limit: int = Query(default=100, ge=1, le=1000),
    format: Literal["json", "jsonl", "csv"] = "json",
) -> list[AuditEvent] | PlainTextResponse:
    """List append-only security and governance audit events (Admin only)."""
    events = await services.store.list_audit_events(
        action=action,
        actor_id=actor_id,
        project_id=project_id,
        since=since,
        limit=limit,
    )
    if format == "jsonl":
        return PlainTextResponse(
            format_audit_jsonl(events),
            media_type="application/x-ndjson",
            headers={"Content-Disposition": 'attachment; filename="audit.jsonl"'},
        )
    if format == "csv":
        return PlainTextResponse(
            format_audit_csv(events),
            media_type="text/csv",
            headers={"Content-Disposition": 'attachment; filename="audit.csv"'},
        )
    return events


@router.get(
    "/admin/usage",
    response_model=UsageSummary,
    dependencies=[Depends(require_role("admin"))],
)
async def get_admin_usage(
    services: ServicesDep,
    month: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}$"),
    project_id: str | None = None,
) -> UsageSummary:
    """Aggregate monthly LLM token usage, USD cost estimates, latency, and DLQ rate (Admin only)."""
    target_month = month or current_month_utc()
    llm_cfg = services.settings.modular.llm
    return await services.store.summarize_usage(
        month=target_month,
        default_project_monthly_tokens=llm_cfg.budgets.default_project_monthly_tokens,
        warn_at_percent=llm_cfg.budgets.warn_at_percent,
        models={
            "primary": services.settings.llm_model,
            "fast": llm_cfg.models.fast.strip() or services.settings.llm_model,
            "embedding": services.settings.embedding_model,
        },
        project_id=project_id,
    )


@router.get(
    "/projects/{project_id}/usage",
    response_model=BudgetStatus,
    dependencies=[Depends(require_role("viewer"))],
)
async def get_project_usage(
    project: ProjectDep,
    services: ServicesDep,
    month: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}$"),
) -> BudgetStatus:
    """Read-only monthly token budget status for the active project budget pill."""
    return await check_project_budget(services.store, services.settings, project.id, month=month)

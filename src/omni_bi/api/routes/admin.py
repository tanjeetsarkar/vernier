"""Admin governance API: audit log, usage telemetry, project budget pills, and user CRUD."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, ConfigDict, Field

from omni_bi.api.deps import ProjectDep, ServicesDep
from omni_bi.security.audit import (
    AuditEvent,
    format_audit_csv,
    format_audit_jsonl,
    record_audit_event,
)
from omni_bi.security.auth import AuthPrincipal, Role, hash_password
from omni_bi.security.rbac import require_role
from omni_bi.telemetry_usage import (
    BudgetStatus,
    UsageSummary,
    check_project_budget,
    current_month_utc,
)

router = APIRouter(tags=["admin"])


class AdminUserView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_id: str
    email: str
    role: Role
    disabled: bool
    monthly_token_limit: int | None = None
    monthly_usd_limit: float | None = None
    effective_monthly_token_limit: int
    effective_monthly_usd_limit: float
    default_model_id: str | None = None
    tokens_used_mtd: int = 0
    usd_used_mtd: float = 0.0
    created_at: str
    updated_at: str


class AdminUserCreateInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=8, max_length=512)
    role: Role = "analyst"
    monthly_token_limit: int | None = Field(default=None, ge=0)
    monthly_usd_limit: float | None = Field(default=None, ge=0.0)
    default_model_id: str | None = Field(default=None, max_length=200)


class AdminUserPatchInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Role | None = None
    disabled: bool | None = None
    new_password: str | None = Field(default=None, min_length=8, max_length=512)
    monthly_token_limit: int | None = Field(default=None, ge=0)
    monthly_usd_limit: float | None = Field(default=None, ge=0.0)
    default_model_id: str | None = Field(default=None, max_length=200)


def _to_user_view(
    row: dict[str, Any],
    *,
    tokens_used: int,
    usd_used: float,
    default_tokens: int,
    default_usd: float,
) -> AdminUserView:
    raw_role = str(row["role"])
    role_val: Role = raw_role if raw_role in {"viewer", "analyst", "approver", "admin"} else "viewer"  # type: ignore[assignment]
    tok_lim = row.get("monthly_token_limit")
    usd_lim = row.get("monthly_usd_limit")
    return AdminUserView(
        user_id=str(row["user_id"]),
        email=str(row["email"]),
        role=role_val,
        disabled=bool(row["disabled"]),
        monthly_token_limit=int(tok_lim) if tok_lim is not None else None,
        monthly_usd_limit=float(usd_lim) if usd_lim is not None else None,
        effective_monthly_token_limit=default_tokens if tok_lim is None else int(tok_lim),
        effective_monthly_usd_limit=default_usd if usd_lim is None else float(usd_lim),
        default_model_id=row.get("default_model_id"),
        tokens_used_mtd=tokens_used,
        usd_used_mtd=round(usd_used, 6),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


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
    limits = services.runtime_config.effective_limits()
    llm_cfg = services.settings.modular.llm
    return await services.store.summarize_usage(
        month=target_month,
        default_project_monthly_tokens=limits.default_org_monthly_tokens,
        warn_at_percent=limits.warn_at_percent,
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
    limits = services.runtime_config.effective_limits()
    return await check_project_budget(
        services.store, services.settings, project.id, month=month, limits=limits
    )


@router.get(
    "/admin/users",
    response_model=list[AdminUserView],
    dependencies=[Depends(require_role("admin"))],
)
async def list_admin_users(
    services: ServicesDep,
    month: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}$"),
) -> list[AdminUserView]:
    """List local user accounts enriched with MTD token/USD usage and effective quotas."""
    target_month = month or current_month_utc()
    limits = services.runtime_config.effective_limits()
    users = await services.store.list_local_users()
    usage_map = await services.store.list_user_usage_by_month(target_month)
    return [
        _to_user_view(
            row,
            tokens_used=usage_map.get(str(row["user_id"]), (0, 0.0))[0],
            usd_used=usage_map.get(str(row["user_id"]), (0, 0.0))[1],
            default_tokens=limits.default_user_monthly_tokens,
            default_usd=limits.default_user_monthly_usd,
        )
        for row in users
    ]


@router.post("/admin/users", response_model=AdminUserView, status_code=201)
async def create_admin_user(
    body: AdminUserCreateInput,
    services: ServicesDep,
    principal: Annotated[AuthPrincipal, Depends(require_role("admin"))],
) -> AdminUserView:
    """Create a local user account with Argon2id password hash and optional budget overrides."""
    limits = services.runtime_config.effective_limits()
    try:
        created = await services.store.create_local_user(
            body.email,
            hash_password(body.password),
            body.role,
            monthly_token_limit=body.monthly_token_limit,
            monthly_usd_limit=body.monthly_usd_limit,
            default_model_id=body.default_model_id,
        )
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    await record_audit_event(
        services.store,
        action="user.created",
        actor_id=principal.subject,
        actor_role=principal.role,
        target_type="user",
        target_id=str(created["user_id"]),
        details={
            "email": created["email"],
            "role": created["role"],
            "monthly_token_limit": created.get("monthly_token_limit"),
            "monthly_usd_limit": created.get("monthly_usd_limit"),
        },
    )
    return _to_user_view(
        created,
        tokens_used=0,
        usd_used=0.0,
        default_tokens=limits.default_user_monthly_tokens,
        default_usd=limits.default_user_monthly_usd,
    )


@router.patch("/admin/users/{user_id}", response_model=AdminUserView)
async def patch_admin_user(
    user_id: str,
    body: AdminUserPatchInput,
    services: ServicesDep,
    principal: Annotated[AuthPrincipal, Depends(require_role("admin"))],
) -> AdminUserView:
    """Update a user's role, lock status, password, default model, or monthly budget overrides."""
    existing = await services.store.get_local_user_by_id(user_id)
    if existing is None:
        raise HTTPException(404, "user not found")

    fields_set = body.model_fields_set
    if existing["role"] == "admin" and not existing["disabled"]:
        demoting = "role" in fields_set and body.role is not None and body.role != "admin"
        disabling = "disabled" in fields_set and body.disabled is True
        if (demoting or disabling) and await services.store.count_active_admins() <= 1:
            raise HTTPException(409, "cannot disable or demote the last active admin")

    updates: dict[str, Any] = {}
    if "role" in fields_set and body.role is not None:
        updates["role"] = body.role
    if "disabled" in fields_set and body.disabled is not None:
        updates["disabled"] = body.disabled
    if body.new_password is not None:
        updates["password_hash"] = hash_password(body.new_password)
    if "monthly_token_limit" in fields_set:
        updates["monthly_token_limit"] = body.monthly_token_limit
    if "monthly_usd_limit" in fields_set:
        updates["monthly_usd_limit"] = body.monthly_usd_limit
    if "default_model_id" in fields_set:
        if body.default_model_id is not None and body.default_model_id.strip():
            from omni_bi.api.routes.settings import list_selectable_models

            allowed_ids = {m.model_id for m in await list_selectable_models(services)}
            if body.default_model_id not in allowed_ids:
                raise HTTPException(
                    403, f"model '{body.default_model_id}' is not in the admin allowlist"
                )
            updates["default_model_id"] = body.default_model_id
        else:
            updates["default_model_id"] = None

    updated = await services.store.update_local_user(user_id, **updates)
    assert updated is not None
    action = "user.role_changed" if "role" in updates and updates["role"] != existing["role"] else "user.updated"
    audit_details = {k: v for k, v in updates.items() if k != "password_hash"}
    if "password_hash" in updates:
        audit_details["password_reset"] = True
    await record_audit_event(
        services.store,
        action=action,
        actor_id=principal.subject,
        actor_role=principal.role,
        target_type="user",
        target_id=user_id,
        details=audit_details,
    )
    limits = services.runtime_config.effective_limits()
    tok_used, usd_used = await services.store.sum_user_usage_for_month(user_id, current_month_utc())
    return _to_user_view(
        updated,
        tokens_used=tok_used,
        usd_used=usd_used,
        default_tokens=limits.default_user_monthly_tokens,
        default_usd=limits.default_user_monthly_usd,
    )

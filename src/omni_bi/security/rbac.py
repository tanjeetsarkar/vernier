"""Hierarchical project RBAC (`viewer < analyst < approver < admin`)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated, Any, Literal

from fastapi import Depends, HTTPException, Request

from omni_bi.config import Settings
from omni_bi.security.auth import AuthPrincipal, Role, get_current_principal

ROLE_RANK: dict[Role, int] = {
    "viewer": 0,
    "analyst": 1,
    "approver": 2,
    "admin": 3,
}


def capabilities_for_role(role: Role, settings: Settings | None = None) -> list[str]:
    """Return deterministic capability keys matching the v1.2 RBAC matrix and `access.yaml`."""
    allow_packs = True
    allow_mcp = False
    if settings is not None:
        ext = settings.modular.access.extensions
        allow_packs = ext.allow_analyst_custom_packs
        allow_mcp = ext.allow_analyst_mcp_servers

    caps: set[str] = {"intelligence:read", "report:export"}
    if has_role(role, "analyst"):
        caps.update({"research:run", "data:write"})
        if allow_packs:
            caps.add("packs:write")
        if allow_mcp:
            caps.add("mcp:test")
    if has_role(role, "approver"):
        caps.add("approvals:decide")
    if has_role(role, "admin"):
        caps.update(
            {
                "packs:write",
                "mcp:test",
                "mcp:manage",
                "secrets:manage",
                "llm:manage",
                "users:manage",
                "audit:read",
                "usage:read_all",
                "settings:manage",
                "backups:manage",
            }
        )
    return sorted(caps)


def has_role(actual: Role, required: Role) -> bool:
    return ROLE_RANK.get(actual, -1) >= ROLE_RANK[required]


async def resolve_effective_role(
    request: Request, principal: AuthPrincipal, project_id: str | None = None
) -> Role:
    """Global admins keep admin everywhere; otherwise check optional project membership override."""
    if principal.role == "admin":
        return "admin"
    target_project = project_id or request.path_params.get("project_id") or request.query_params.get("project_id")
    services = getattr(request.app.state, "services", None)
    if target_project and services is not None:
        override = await services.store.get_project_membership(str(target_project), principal.subject)
        if override in ROLE_RANK:
            override_role: Role = override  # type: ignore[assignment]
            return override_role
    return principal.role


def require_role(minimum: Role) -> Callable[..., Any]:
    """FastAPI dependency enforcing at least `minimum` role on a route."""

    async def _check(
        request: Request,
        principal: Annotated[AuthPrincipal, Depends(get_current_principal)],
    ) -> AuthPrincipal:
        effective = await resolve_effective_role(request, principal)
        if not has_role(effective, minimum):
            raise HTTPException(
                status_code=403,
                detail=f"insufficient role: requires {minimum}",
            )
        return principal

    return _check


def require_extension_permission(kind: Literal["packs", "mcp"]) -> Callable[..., Any]:
    """Enforce `config/access.yaml` extension policy dynamically (`analyst` vs `admin`)."""

    async def _check(
        request: Request,
        principal: Annotated[AuthPrincipal, Depends(get_current_principal)],
    ) -> AuthPrincipal:
        services = getattr(request.app.state, "services", None)
        ext = services.settings.modular.access.extensions if services is not None else None
        allow_analyst = (
            ext.allow_analyst_custom_packs if kind == "packs" else ext.allow_analyst_mcp_servers
        ) if ext is not None else (kind == "packs")
        minimum: Role = "analyst" if allow_analyst else "admin"
        effective = await resolve_effective_role(request, principal)
        if not has_role(effective, minimum):
            raise HTTPException(
                status_code=403,
                detail=f"insufficient role: requires {minimum}",
            )
        return principal

    return _check

"""Hierarchical project RBAC (`viewer < analyst < approver < admin`)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated, Any

from fastapi import Depends, HTTPException, Request

from omni_bi.security.auth import AuthPrincipal, Role, get_current_principal

ROLE_RANK: dict[Role, int] = {
    "viewer": 0,
    "analyst": 1,
    "approver": 2,
    "admin": 3,
}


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

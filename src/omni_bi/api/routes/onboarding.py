"""REST routes for curated v2.1 beachhead Starter Packs & hosted-first onboarding."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException

from omni_bi.api.deps import ServicesDep
from omni_bi.onboarding import (
    StarterPackLaunchRequest,
    StarterPackLaunchResponse,
    StarterPackSummary,
    launch_starter_pack,
    list_starter_packs,
)
from omni_bi.security.audit import record_audit_event
from omni_bi.security.auth import AuthPrincipal
from omni_bi.security.rbac import require_role

router = APIRouter(prefix="/onboarding", tags=["onboarding"])


@router.get("/starter-packs", response_model=list[StarterPackSummary])
async def get_starter_packs(
    _principal: Annotated[AuthPrincipal, Depends(require_role("viewer"))],
) -> list[StarterPackSummary]:
    """List the 3 curated beachhead Starter Packs with bundled evidence and Playbooks."""
    del _principal
    return list_starter_packs()


@router.post(
    "/starter-packs/{pack_id}/launch",
    response_model=StarterPackLaunchResponse,
    status_code=201,
)
async def launch_pack(
    pack_id: str,
    services: ServicesDep,
    principal: Annotated[AuthPrincipal, Depends(require_role("analyst"))],
    body: StarterPackLaunchRequest | None = None,
) -> StarterPackLaunchResponse:
    """Provision a pre-seeded project (CSV + PDF + Living Brief + Graph + 2 Playbooks) in < 3s."""
    try:
        res = await launch_starter_pack(
            services,
            pack_id,
            actor_id=principal.subject,
            project_name=body.project_name if body else None,
        )
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    await record_audit_event(
        services.store,
        action="config.updated",
        actor_id=principal.subject,
        actor_role=principal.role,
        target_type="starter_pack",
        target_id=pack_id,
        project_id=res.project_id,
        details={"report_id": res.report_id, "elapsed_ms": res.elapsed_ms},
    )
    return res

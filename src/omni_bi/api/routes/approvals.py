"""HITL approvals: list pending actions and approve/reject them (exactly-once execution)."""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query

from omni_bi.api.deps import ProjectDep, RunsDep, ServicesDep
from omni_bi.harness.runner import ConflictError, NotFoundError
from omni_bi.models import ApprovalDecisionRequest, ApprovalRequest
from omni_bi.security.rbac import require_role

router = APIRouter(tags=["approvals"])


@router.get("/approvals", response_model=list[ApprovalRequest])
async def list_approvals(
    services: ServicesDep,
    project: ProjectDep,
    status: Annotated[Literal["pending", "approved", "rejected"] | None, Query()] = None,
    run_id: str | None = None,
) -> list[ApprovalRequest]:
    return await services.store.list_approvals(status=status, run_id=run_id, project_id=project.id)


@router.post(
    "/approvals/{approval_id}/decide",
    response_model=ApprovalRequest,
    dependencies=[Depends(require_role("approver"))],
)
async def decide(
    approval_id: str, body: ApprovalDecisionRequest, runs: RunsDep, project: ProjectDep
) -> ApprovalRequest:
    """Approve or reject; the run resumes in the background (watch its stream)."""
    try:
        return await runs.decide(approval_id, body.decision, body.note, project_id=project.id)
    except NotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ConflictError as exc:
        raise HTTPException(409, str(exc)) from exc

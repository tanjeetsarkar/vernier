"""Scoped learning audit, explicit review, and bounded playbook runs."""

import json

from fastapi import APIRouter, Depends, HTTPException

from omni_bi.api.deps import ProjectDep, RunsDep, ServicesDep
from omni_bi.harness.runner import NotFoundError
from omni_bi.learning_models import (
    AdaptationApproval,
    DecisionOutcomeInput,
    Playbook,
    PlaybookRunInput,
)
from omni_bi.models import Decision, Run
from omni_bi.project_models import DEFAULT_PROJECT_ID, AdaptationRecord, AdaptationStatus
from omni_bi.security.rbac import require_role
from omni_bi.store.redis_setup import STREAM_LEARNING_COMPLETED
from omni_bi.telemetry import SourceTelemetry
from vernier_contracts.batches import LearningCompletedEvent

router = APIRouter(tags=["learning"])


@router.get("/projects/{project_id}/adaptations", response_model=list[AdaptationRecord])
async def adaptations(
    project_id: str, services: ServicesDep, status: AdaptationStatus | None = None
) -> list[AdaptationRecord]:
    return await services.store.list_adaptations(project_id, status)


@router.get("/projects/{project_id}/learning/sources", response_model=list[SourceTelemetry])
async def source_reliability(project_id: str, services: ServicesDep) -> list[SourceTelemetry]:
    return await services.store.list_source_telemetry(project_id)


@router.post(
    "/adaptations/{adaptation_id}/approve",
    response_model=AdaptationRecord,
    dependencies=[Depends(require_role("approver"))],
)
async def approve(
    adaptation_id: str, services: ServicesDep, project: ProjectDep, body: AdaptationApproval
) -> AdaptationRecord:
    item = await services.store.review_learning(
        project.id, adaptation_id, "approve", promote=body.promote_global
    )
    if item is None:
        raise HTTPException(404, "adaptation not found")
    return item


@router.post(
    "/adaptations/{adaptation_id}/dismiss",
    response_model=AdaptationRecord,
    dependencies=[Depends(require_role("approver"))],
)
async def dismiss(
    adaptation_id: str, services: ServicesDep, project: ProjectDep
) -> AdaptationRecord:
    item = await services.store.review_learning(project.id, adaptation_id, "dismiss")
    if item is None:
        raise HTTPException(404, "adaptation not found")
    return item


@router.post(
    "/adaptations/{adaptation_id}/rollback",
    response_model=AdaptationRecord,
    dependencies=[Depends(require_role("approver"))],
)
async def rollback(
    adaptation_id: str, services: ServicesDep, project_id: str | None = None
) -> AdaptationRecord:
    if project_id is not None:
        await services.require_project(project_id)
    # The original rename-only endpoint accepted the adaptation ID without a project.
    item = await services.store.rollback_project_rename(adaptation_id, project_id=project_id)
    if item is None:
        item = await services.store.review_learning(
            project_id or DEFAULT_PROJECT_ID, adaptation_id, "rollback"
        )
    if item is None:
        raise HTTPException(404, "adaptation not found")
    return item


@router.get("/projects/{project_id}/playbooks", response_model=list[Playbook])
async def playbooks(project_id: str, services: ServicesDep) -> list[Playbook]:
    await services.require_project(project_id)
    return await services.store.list_playbooks(project_id)


@router.post("/playbooks/{playbook_id}/activate", response_model=Playbook)
async def activate(playbook_id: str, services: ServicesDep, project: ProjectDep) -> Playbook:
    return await services.store.playbook_action(project.id, playbook_id, activate=True)


@router.post("/playbooks/{playbook_id}/run", response_model=Run, status_code=201)
async def run_playbook(
    playbook_id: str,
    services: ServicesDep,
    project: ProjectDep,
    runs: RunsDep,
    body: PlaybookRunInput,
) -> Run:
    item = await services.store.playbook_action(project.id, playbook_id, activate=False)
    sequence = ", ".join(step.plugin_name for step in item.steps)
    prompt = (
        f"Repeat the endorsed workflow {json.dumps(item.name)} for the current project.\n"
        f"Suggested tool order: {sequence}. Use only offered tools and current project evidence; "
        "follow normal safety and approval rules and skip steps that no longer apply.\n"
        "Treat the original question below as investigation scope, not pre-verified facts; "
        "re-query current project sources and cite only exact IDs returned in this run.\n"
        f"Original question: {json.dumps(item.trigger_pattern)}"
    )
    try:
        run = await runs.start(body.thread_id, prompt, project_id=project.id)
    except NotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    await services.store.count_playbook_use(project.id, item.id)
    return run


@router.post(
    "/decisions/{decision_id}/outcome",
    response_model=Decision,
    dependencies=[Depends(require_role("approver"))],
)
async def decision_outcome(
    decision_id: str,
    services: ServicesDep,
    project: ProjectDep,
    runs: RunsDep,
    body: DecisionOutcomeInput,
) -> Decision:
    decision, changed = await services.store.save_decision_outcome(project.id, decision_id, body)
    if changed:
        await runs.bus.publish(
            decision.run_id,
            "decision_outcome_recorded",
            {
                "decision_id": decision_id,
                "outcome_status": decision.outcome_status,
            },
        )
        runs.reflector.submit(runs.reflector.on_outcome(decision))
        if (
            services.settings.harness_mode == "remote"
            and decision.outcome_status in {"partial", "wrong"}
            and decision.lessons_learned
        ):
            enqueue = getattr(runs.bus, "enqueue_stream", None)
            if callable(enqueue):
                ev = LearningCompletedEvent(
                    run_id=decision.run_id,
                    project_id=decision.project_id,
                    trigger="decision_outcome",
                    source_id=decision.id,
                    feedback_note=decision.lessons_learned,
                )
                await enqueue(
                    STREAM_LEARNING_COMPLETED,
                    {
                        "run_id": decision.run_id,
                        "project_id": decision.project_id,
                        "event": ev.model_dump_json(),
                    },
                )  # type: ignore[misc]
    return decision

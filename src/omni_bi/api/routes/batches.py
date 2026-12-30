"""Bulk orchestration REST routes (`POST /v1/batches`, list, inspect, cancel)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query

from omni_bi.api.deps import ProjectDep, RunsDep, ServicesDep
from omni_bi.security.auth import AuthPrincipal
from omni_bi.security.principal_jwt import sign_principal_token
from omni_bi.security.rbac import require_role
from omni_bi.store.redis_setup import STREAM_CORE_WORKER, STREAM_HARNESS_BATCH
from vernier_contracts.batches import (
    TERMINAL_BATCH_STATUSES,
    BatchCreateRequest,
    BatchJobDetail,
    BatchSubJobMessage,
)
from vernier_contracts.jobs import BatchJob, BatchJobStatus, SubJob

router = APIRouter(tags=["batches"])


@router.post("/batches", response_model=BatchJobDetail, status_code=201)
async def create_batch(
    body: BatchCreateRequest,
    services: ServicesDep,
    project: ProjectDep,
    principal: Annotated[AuthPrincipal, Depends(require_role("analyst"))],
) -> BatchJobDetail:
    """Create a parent `BatchJob` idempotently and fan out child `SubJob`s to Redis Streams."""
    if body.job_type == "bulk_transform":
        raise HTTPException(
            501, "bulk_transform batch execution is not implemented yet"
        )
    enqueue = getattr(services.bus, "enqueue_stream", None)
    if not callable(enqueue):
        raise HTTPException(503, "bulk batches require BUS_BACKEND=redis")

    now = datetime.now(UTC)
    batch_id = f"bat_{uuid.uuid4().hex[:16]}"
    job = BatchJob(
        batch_id=batch_id,
        project_id=project.id,
        created_by=principal.subject,
        job_type=body.job_type,
        status="queued",
        total_items=len(body.items),
        completed_items=0,
        failed_items=0,
        max_in_flight=body.max_in_flight,
        idempotency_key=body.idempotency_key,
        created_at=now,
        updated_at=now,
    )
    items = [
        SubJob(
            item_id=f"bit_{uuid.uuid4().hex[:16]}",
            batch_id=batch_id,
            item_index=idx,
            payload_json=dict(payload),
            status="queued",
            attempts=0,
            max_retries=body.max_retries,
            updated_at=now,
        )
        for idx, payload in enumerate(body.items)
    ]
    saved, saved_items, created = await services.store.create_batch_job(job, items)
    if created:
        target_stream = (
            STREAM_HARNESS_BATCH if body.job_type == "bulk_research" else STREAM_CORE_WORKER
        )
        token = (
            sign_principal_token(principal, services.settings, project_id=project.id)
            if body.job_type == "bulk_research"
            else ""
        )
        for item in saved_items:
            msg = BatchSubJobMessage(
                batch_id=saved.batch_id,
                item_id=item.item_id,
                item_index=item.item_index,
                project_id=project.id,
                user_id=principal.subject,
                job_type=saved.job_type,
                payload_json=item.payload_json,
                principal_token=token,
                max_retries=item.max_retries,
            )
            await enqueue(target_stream, {"subjob": msg.model_dump(mode="json")})  # type: ignore[misc]
    counts = await services.store.get_batch_counts(saved.batch_id)
    return BatchJobDetail(batch=saved, counts=counts, items=saved_items)


@router.get("/batches", response_model=list[BatchJob])
async def list_batches(
    services: ServicesDep,
    project: ProjectDep,
    status: Annotated[BatchJobStatus | None, Query()] = None,
) -> list[BatchJob]:
    return await services.store.list_batch_jobs(project.id, status=status)


@router.get("/batches/{batch_id}", response_model=BatchJobDetail)
async def get_batch(
    batch_id: str, services: ServicesDep, project: ProjectDep
) -> BatchJobDetail:
    job = await services.store.get_batch_job(batch_id, project.id)
    if job is None:
        raise HTTPException(404, "batch job not found")
    counts = await services.store.get_batch_counts(batch_id)
    items = await services.store.list_batch_items(batch_id)
    return BatchJobDetail(batch=job, counts=counts, items=items)


@router.post("/batches/{batch_id}/cancel", response_model=BatchJob)
async def cancel_batch(
    batch_id: str,
    services: ServicesDep,
    runs: RunsDep,
    project: ProjectDep,
    principal: Annotated[AuthPrincipal, Depends(require_role("analyst"))],
) -> BatchJob:
    del principal
    existing = await services.store.get_batch_job(batch_id, project.id)
    if existing is None:
        raise HTTPException(404, "batch job not found")
    if existing.status in TERMINAL_BATCH_STATUSES:
        raise HTTPException(409, f"batch job already {existing.status}")
    items = await services.store.list_batch_items(batch_id, status="running")
    job = await services.store.cancel_batch_job(batch_id, project.id)
    if job is None:
        raise HTTPException(404, "batch job not found")
    for item in items:
        if item.run_id:
            try:
                await runs.cancel(item.run_id)
            except (LookupError, RuntimeError):
                continue
    return job

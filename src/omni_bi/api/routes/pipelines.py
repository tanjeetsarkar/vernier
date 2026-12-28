"""`/v1/pipelines/*`: non-blocking Medallion sync triggers, run status, and DLQ inspection/replay.

FastAPI routes in this module never write Silver Parquet or DuckDB catalog tables; all mutating
pipeline work is enqueued onto the configured `JobQueue` for execution by `vernier-worker`.
"""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from omni_bi.api.deps import ServicesDep
from omni_bi.models import new_id, utcnow
from omni_bi.pipeline.models import DlqRecord, PipelineRun, PipelineStage
from omni_bi.project_models import DEFAULT_PROJECT_ID
from omni_bi.security.rbac import require_role
from omni_bi.security.secrets import SecretsCipher, SecretsError, is_encrypted

router = APIRouter(tags=["pipelines"])


class PipelineSyncRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: str = DEFAULT_PROJECT_ID
    ingestor_name: str | None = Field(default=None, max_length=80)
    params: dict[str, Any] = Field(default_factory=dict)
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=240)


class PipelineSyncResponse(BaseModel):
    pipeline_run_id: str
    job_id: str
    status: PipelineStage
    idempotent_replay: bool = False


class DlqReplayEnqueueResponse(BaseModel):
    dlq_id: str
    job_id: str
    status: str = "queued"


def _reject_http_local_paths(ingestor_name: str, params: dict[str, Any]) -> None:
    if "path" in params:
        raise HTTPException(400, "local paths are not accepted over HTTP; use /v1/ingest/upload")
    if ingestor_name == "dlt_connector":
        source_type = params.get("source_type")
        source_cfg = params.get("source_config")
        if source_type == "filesystem" or (
            isinstance(source_cfg, dict) and "path" in source_cfg
        ):
            raise HTTPException(400, "filesystem paths are not accepted over HTTP")


@router.post(
    "/pipelines/{source_id}/sync",
    response_model=PipelineSyncResponse,
    status_code=202,
    dependencies=[Depends(require_role("analyst"))],
)
async def trigger_pipeline_sync(
    source_id: str,
    services: ServicesDep,
    body: PipelineSyncRequest | None = None,
) -> PipelineSyncResponse:
    """Enqueue an async pipeline sync job on the configured `JobQueue` and return `202 Accepted`."""
    req = body or PipelineSyncRequest()
    await services.require_project(req.project_id, active=True)

    schedule = await services.store.get_sync_schedule_by_source(req.project_id, source_id)
    ingestor_name = req.ingestor_name
    params = dict(req.params)
    params_from_http = bool(req.params)

    if schedule is not None and ingestor_name is None:
        ingestor_name = schedule.ingestor_name
        if not params:
            if is_encrypted(schedule.config_encrypted):
                # Validate decryptability eagerly, then pass encrypted payload to worker (never plaintext in queue).
                try:
                    SecretsCipher(services.settings.omni_bi_master_key).decrypt_json(
                        schedule.config_encrypted
                    )
                except SecretsError as exc:
                    raise HTTPException(503, str(exc)) from exc
                params = {"_encrypted_config": schedule.config_encrypted}
                params_from_http = False
            else:
                try:
                    loaded = json.loads(schedule.config_encrypted)
                except json.JSONDecodeError as exc:
                    raise HTTPException(
                        400, "schedule configuration is neither valid JSON nor Fernet-encrypted"
                    ) from exc
                if not isinstance(loaded, dict):
                    raise HTTPException(400, "schedule configuration must be a JSON object")
                params = loaded
                params_from_http = False
    elif ingestor_name is None:
        dataset = await services.store.get_dataset(source_id, project_id=req.project_id)
        if dataset is None:
            raise HTTPException(404, f"unknown pipeline source {source_id!r}")
        raise HTTPException(
            400,
            f"source {source_id!r} has no sync schedule; supply ingestor_name and params to sync",
        )

    if ingestor_name not in services.registry.ingestors:
        raise HTTPException(404, f"unknown ingestor {ingestor_name!r}")
    if params_from_http:
        _reject_http_local_paths(ingestor_name, params)

    if ingestor_name in {"dlt_connector", "rss_news", "web_url"} and "source_id" not in params:
        params["source_id"] = source_id

    idempotency_key = req.idempotency_key or f"{source_id}:manual:{new_id('req')}"
    existing = await services.store.get_pipeline_run_by_idempotency_key(idempotency_key)
    idempotent_replay = existing is not None
    run = existing or await services.store.create_pipeline_run(
        PipelineRun(
            run_id=new_id("prn"),
            project_id=req.project_id,
            source_id=source_id,
            idempotency_key=idempotency_key,
            stage=PipelineStage.QUEUED,
            started_at=utcnow(),
        )
    )
    job = await services.job_queue.enqueue(
        "pipeline_sync",
        {
            "project_id": req.project_id,
            "source_id": source_id,
            "pipeline_run_id": run.run_id,
            "ingestor_name": ingestor_name,
            "params": params,
        },
        idempotency_key=f"pipeline_sync:{run.idempotency_key}",
    )
    return PipelineSyncResponse(
        pipeline_run_id=run.run_id,
        job_id=job.id,
        status=run.stage,
        idempotent_replay=idempotent_replay,
    )


@router.get("/pipelines/runs", response_model=list[PipelineRun])
async def list_pipeline_runs(
    services: ServicesDep,
    project_id: str | None = None,
    source_id: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
) -> list[PipelineRun]:
    """List pipeline runs ordered newest first."""
    return await services.store.list_pipeline_runs(
        project_id=project_id, source_id=source_id, limit=limit
    )


@router.get("/pipelines/runs/{run_id}", response_model=PipelineRun)
async def get_pipeline_run(run_id: str, services: ServicesDep) -> PipelineRun:
    """Fetch one pipeline run by ID."""
    run = await services.store.get_pipeline_run(run_id)
    if run is None:
        raise HTTPException(404, "pipeline run not found")
    return run


@router.get("/pipelines/dlq", response_model=list[DlqRecord])
async def list_dlq_records(
    services: ServicesDep,
    source_id: str | None = None,
    pipeline_run_id: str | None = None,
    replayed: bool | None = None,
    limit: int = Query(default=100, ge=1, le=500),
) -> list[DlqRecord]:
    """Inspect quarantined Dead-Letter Queue records."""
    return await services.store.list_dlq_records(
        source_id=source_id,
        pipeline_run_id=pipeline_run_id,
        replayed=replayed,
        limit=limit,
    )


@router.post(
    "/pipelines/dlq/{dlq_id}/replay",
    response_model=DlqReplayEnqueueResponse,
    status_code=202,
    dependencies=[Depends(require_role("admin"))],
)
async def replay_dlq(
    dlq_id: str,
    services: ServicesDep,
    project_id: str = DEFAULT_PROJECT_ID,
) -> DlqReplayEnqueueResponse:
    """Enqueue async re-validation and Silver snapshot replay for a quarantined DLQ record."""
    record = await services.store.get_dlq_record(dlq_id)
    if record is None:
        raise HTTPException(404, "DLQ record not found")
    if record.replayed:
        raise HTTPException(409, "DLQ record has already been replayed")
    job = await services.job_queue.enqueue(
        "dlq_replay",
        {"dlq_id": dlq_id, "project_id": project_id},
        idempotency_key=f"dlq_replay:{dlq_id}",
    )
    return DlqReplayEnqueueResponse(dlq_id=dlq_id, job_id=job.id, status="queued")

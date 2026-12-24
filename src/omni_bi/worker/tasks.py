"""Task handler registry for the background worker (M1 noop + M2 pipeline sync & DLQ replay)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from omni_bi.config import Settings
from omni_bi.models import utcnow
from omni_bi.pipeline.dlq import replay_dlq_record
from omni_bi.pipeline.models import PipelineStage
from omni_bi.worker.queue import Job

TaskHandler = Callable[[Job], Awaitable[dict[str, Any] | None]]


class TaskRegistry:
    """Maps durable job `task_type` names to async worker handlers."""

    def __init__(self) -> None:
        self._handlers: dict[str, TaskHandler] = {}

    def register(self, task_type: str, handler: TaskHandler) -> None:
        self._handlers[task_type] = handler

    def get(self, task_type: str) -> TaskHandler | None:
        return self._handlers.get(task_type)

    def names(self) -> list[str]:
        return sorted(self._handlers)


async def _noop_task(job: Job) -> dict[str, Any]:
    return {"ok": True, "task_type": job.task_type, "echo": job.payload}


def build_default_tasks() -> TaskRegistry:
    """Return the baseline M1 task registry (does not open DuckDB or external clients)."""
    registry = TaskRegistry()
    registry.register("noop", _noop_task)
    return registry


def build_pipeline_tasks(
    settings: Settings,
    *,
    services_factory: Callable[[], Awaitable[Any]] | None = None,
) -> TaskRegistry:
    """Return a task registry wired for M2 `pipeline_sync` and `dlq_replay` background jobs."""
    from omni_bi.services import build_services

    async def _acquire_services() -> tuple[Any, bool]:
        if services_factory is not None:
            return await services_factory(), False
        return await build_services(settings), True

    async def _pipeline_sync(job: Job) -> dict[str, Any]:
        payload = job.payload
        project_id = str(payload["project_id"])
        source_id = str(payload["source_id"])
        pipeline_run_id = str(payload["pipeline_run_id"])
        ingestor_name = str(payload["ingestor_name"])
        params = dict(payload.get("params") or {})

        services, owns_services = await _acquire_services()
        try:
            run = await services.store.get_pipeline_run(pipeline_run_id)
            if run is not None:
                await services.store.update_pipeline_run(
                    pipeline_run_id, stage=PipelineStage.ACQUIRING
                )
            try:
                response = await services.ingest(ingestor_name, params, project_id=project_id)
            except Exception as exc:
                if run is not None:
                    await services.store.update_pipeline_run(
                        pipeline_run_id,
                        stage=PipelineStage.FAILED,
                        error_message=str(exc)[:1000],
                        completed_at=utcnow(),
                    )
                raise

            # If ingest created its own child PipelineRun (e.g. local_dataset / dlt_connector),
            # mirror its summary fields onto the outer job-tracked PipelineRun.
            final_stage = PipelineStage.READY
            rows_ingested = sum(d.row_count for d in response.datasets)
            rows_quarantined = 0
            bronze_hash: str | None = response.datasets[0].blob_hash if response.datasets else None
            silver_path: str | None = (
                response.datasets[0].active_snapshot_path if response.datasets else None
            )
            quality_checks = []
            if response.datasets:
                child_run_id = response.datasets[0].metadata.get("pipeline_run_id")
                child = (
                    await services.store.get_pipeline_run(str(child_run_id))
                    if child_run_id
                    else None
                )
                if child is not None:
                    final_stage = child.stage
                    rows_ingested = child.rows_ingested
                    rows_quarantined = child.rows_quarantined
                    bronze_hash = child.bronze_hash
                    silver_path = child.silver_snapshot_path
                    quality_checks = child.quality_checks

            if run is not None:
                await services.store.update_pipeline_run(
                    pipeline_run_id,
                    stage=final_stage,
                    bronze_hash=bronze_hash,
                    silver_snapshot_path=silver_path,
                    rows_ingested=rows_ingested,
                    rows_quarantined=rows_quarantined,
                    quality_checks=quality_checks,
                    completed_at=utcnow(),
                )
            return {
                "pipeline_run_id": pipeline_run_id,
                "source_id": source_id,
                "stage": str(final_stage),
                "datasets": [d.id for d in response.datasets],
                "documents": [d.id for d in response.documents],
                "warnings": response.warnings,
            }
        finally:
            if owns_services:
                await services.close()

    async def _dlq_replay(job: Job) -> dict[str, Any]:
        payload = job.payload
        dlq_id = str(payload["dlq_id"])
        project_id = payload.get("project_id")
        services, owns_services = await _acquire_services()
        try:
            result = await replay_dlq_record(
                services.store,
                silver_dir=settings.silver_dir,
                dlq_id=dlq_id,
                project_id=str(project_id) if project_id else None,
            )
            return result.model_dump(mode="json")
        finally:
            if owns_services:
                await services.close()

    registry = build_default_tasks()
    registry.register("pipeline_sync", _pipeline_sync)
    registry.register("dlq_replay", _dlq_replay)
    return registry

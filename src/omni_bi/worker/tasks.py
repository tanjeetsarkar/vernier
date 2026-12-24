"""Task handler registry for background worker (noop, pipeline_sync, dlq_replay, watch_eval)."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from croniter import croniter

from omni_bi.config import Settings
from omni_bi.models import utcnow
from omni_bi.pipeline.dlq import replay_dlq_record
from omni_bi.pipeline.models import PipelineStage
from omni_bi.redact import redact_text
from omni_bi.security.secrets import SecretsCipher, is_encrypted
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


def _next_run(cron_expr: str, now: datetime) -> datetime:
    return croniter(cron_expr, now.astimezone(UTC)).get_next(datetime).astimezone(UTC)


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
    """Return a task registry wired for pipeline_sync, dlq_replay, and watch_eval jobs."""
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
        if isinstance(params.get("_encrypted_config"), str) and is_encrypted(
            params["_encrypted_config"]
        ):
            params = SecretsCipher(settings.omni_bi_master_key).decrypt_json(
                params["_encrypted_config"]
            )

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
                        error_message=redact_text(str(exc), 1000),
                        completed_at=utcnow(),
                    )
                raise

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

            # Re-run enabled watches linked to the refreshed source.
            enqueued_watches: list[str] = []
            if final_stage in {PipelineStage.READY, PipelineStage.DEGRADED}:
                linked_source_ids = {source_id, *(d.id for d in response.datasets)}
                seen: set[str] = set()
                for sid in linked_source_ids:
                    watches = await services.store.list_watches(
                        project_id=project_id, source_id=sid, enabled_only=True
                    )
                    for watch in watches:
                        if watch.watch_id in seen:
                            continue
                        seen.add(watch.watch_id)
                        await services.job_queue.enqueue(
                            "watch_eval",
                            {"watch_id": watch.watch_id, "project_id": project_id},
                            idempotency_key=f"watch_eval:{watch.watch_id}:sync:{pipeline_run_id}",
                        )
                        enqueued_watches.append(watch.watch_id)

            return {
                "pipeline_run_id": pipeline_run_id,
                "source_id": source_id,
                "stage": str(final_stage),
                "datasets": [d.id for d in response.datasets],
                "documents": [d.id for d in response.documents],
                "warnings": response.warnings,
                "triggered_watches": enqueued_watches,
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

    async def _watch_eval(job: Job) -> dict[str, Any]:
        watch_id = str(job.payload["watch_id"])
        services, owns_services = await _acquire_services()
        try:
            watch = await services.store.get_watch(watch_id)
            if watch is None:
                return {"ok": False, "error": "watch not found"}
            now = utcnow()
            next_at = _next_run(watch.cron_expr, now) if watch.enabled else None
            entry = (
                await services.store.get_semantic_entry(watch.semantic_entry_id)
                if watch.semantic_entry_id
                else None
            )
            if entry is None or not entry.sql_expression:
                await services.store.update_watch(
                    watch.watch_id,
                    last_run_at=now,
                    next_run_at=next_at,
                    last_status="error",
                    last_result={"error": "semantic entry or SQL expression missing", "ran_at": now.isoformat()},
                    updated_at=now,
                )
                return {"ok": False, "watch_id": watch.watch_id, "error": "missing sql_expression"}

            project = await services.require_project(watch.project_id)
            ctx = services.context(
                project_id=watch.project_id,
                include_global_knowledge=project.include_global_knowledge,
            )
            try:
                sql_res = await ctx.analytics.execute_readonly_sql(
                    entry.sql_expression,
                    row_limit=min(settings.sql_row_limit, 50),
                    timeout_seconds=settings.sql_timeout_seconds,
                )
            except Exception as exc:
                err = redact_text(str(exc), 400)
                await services.store.update_watch(
                    watch.watch_id,
                    last_run_at=now,
                    next_run_at=next_at,
                    last_status="error",
                    last_result={"error": err, "ran_at": now.isoformat()},
                    updated_at=now,
                )
                return {"ok": False, "watch_id": watch.watch_id, "error": err}

            rows_preview = sql_res.rows[:10]
            digest = hashlib.sha256(
                json.dumps({"c": sql_res.columns, "r": rows_preview}, sort_keys=True, default=str).encode()
            ).hexdigest()
            prev_digest = watch.last_result.get("digest")
            changed = prev_digest is not None and prev_digest != digest
            result_payload: dict[str, Any] = {
                "ran_at": now.isoformat(),
                "columns": sql_res.columns,
                "rows": rows_preview,
                "row_count": sql_res.row_count,
                "truncated": sql_res.truncated,
                "digest": digest,
                "changed": changed,
                "decision_id": watch.decision_id,
            }
            await services.store.update_watch(
                watch.watch_id,
                last_run_at=now,
                next_run_at=next_at,
                last_status="ok",
                last_result=result_payload,
                updated_at=now,
            )
            return {"ok": True, "watch_id": watch.watch_id, "changed": changed, "row_count": sql_res.row_count}
        finally:
            if owns_services:
                await services.close()

    registry = build_default_tasks()
    registry.register("pipeline_sync", _pipeline_sync)
    registry.register("dlq_replay", _dlq_replay)
    registry.register("watch_eval", _watch_eval)
    return registry

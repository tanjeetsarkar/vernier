"""Bulk `bulk_research` fan-out consumer for `vernier:jobs:harness:batch`."""

from __future__ import annotations

import json
import logging
import uuid
from typing import Any

from vernier_contracts.batches import BatchSubJobMessage
from vernier_contracts.jobs import RunBudget, RunJob
from vernier_contracts.streams import (
    GROUP_HARNESS_WORKERS,
    STREAM_DLQ,
    STREAM_HARNESS_BATCH,
)
from vernier_harness.config import HarnessSettings
from vernier_harness.llm import HarnessLLMClient
from vernier_harness.loop import EventPublisher, HarnessLoop
from vernier_harness.pg_store import HarnessPgStore
from vernier_harness.skills_runtime import SandboxClient, SkillRegistryCache
from vernier_harness.tools import CoreRpcClient

log = logging.getLogger(__name__)


async def _send_batch_dlq(
    redis_client: Any, entry_id: str, fields: dict[str, str], error: str
) -> None:
    await redis_client.xadd(
        STREAM_DLQ,
        {
            "origin_stream": STREAM_HARNESS_BATCH,
            "origin_entry_id": entry_id,
            "payload": json.dumps(fields, separators=(",", ":")),
            "error": error[:1000],
        },
        maxlen=10_000,
        approximate=True,
    )


async def _requeue_batch_entry(redis_client: Any, raw_subjob: str) -> None:
    """Append a retry entry *before* updating DB/ACKing so crashes never orphan queued items."""
    await redis_client.xadd(
        STREAM_HARNESS_BATCH, {"subjob": raw_subjob}, maxlen=100_000, approximate=True
    )


async def process_batch_entry(
    *,
    settings: HarnessSettings,
    pg: HarnessPgStore,
    redis_client: Any,
    llm: HarnessLLMClient,
    publish_event: EventPublisher,
    skill_cache: SkillRegistryCache,
    sandbox: SandboxClient | None,
    http_client: Any | None,
    entry_id: str,
    fields: dict[str, str],
) -> str:
    """Process one `vernier:jobs:harness:batch` entry with non-blocking retry and DLQ quarantine."""
    raw = fields.get("subjob")
    if not raw:
        await _send_batch_dlq(redis_client, entry_id, fields, "missing subjob payload")
        await redis_client.xack(STREAM_HARNESS_BATCH, GROUP_HARNESS_WORKERS, entry_id)
        return "dlq"
    try:
        msg = BatchSubJobMessage.model_validate_json(raw)
    except Exception as exc:
        await _send_batch_dlq(redis_client, entry_id, fields, f"invalid subjob: {exc}")
        await redis_client.xack(STREAM_HARNESS_BATCH, GROUP_HARNESS_WORKERS, entry_id)
        return "dlq"

    claimed, deferred = await pg.claim_batch_item(msg.item_id)
    if deferred:
        # Leave un-ACKed for XAUTOCLAIM reclaim once an active slot frees.
        return "deferred"
    if claimed is None:
        await redis_client.xack(STREAM_HARNESS_BATCH, GROUP_HARNESS_WORKERS, entry_id)
        return "skipped"

    if msg.job_type != "bulk_research":
        err = f"unsupported Harness batch job_type: {msg.job_type}"
        await pg.fail_batch_item(msg.item_id, error=err, retryable=False)
        await _send_batch_dlq(redis_client, entry_id, fields, err)
        await redis_client.xack(STREAM_HARNESS_BATCH, GROUP_HARNESS_WORKERS, entry_id)
        return "dlq"

    prompt = str(msg.payload_json.get("prompt") or "").strip()
    if not prompt or not msg.principal_token:
        err = "bulk_research item requires non-empty 'prompt' and 'principal_token'"
        await pg.fail_batch_item(msg.item_id, error=err, retryable=False)
        await _send_batch_dlq(redis_client, entry_id, fields, err)
        await redis_client.xack(STREAM_HARNESS_BATCH, GROUP_HARNESS_WORKERS, entry_id)
        return "dlq"

    run_id = str(claimed.get("run_id") or f"run_{uuid.uuid4().hex[:16]}")
    thread_id = f"thr_bat_{msg.item_id}"
    try:
        await pg.create_batch_run(
            run_id=run_id, thread_id=thread_id, project_id=msg.project_id, prompt=prompt
        )
        svc_token = (
            settings.internal_service_token.get_secret_value()
            if settings.internal_service_token is not None
            else None
        )
        rpc = CoreRpcClient(
            base_url=settings.core_internal_url,
            principal_token=msg.principal_token,
            run_id=run_id,
            service_token=svc_token,
            timeout_seconds=settings.core_rpc_timeout_seconds,
            http_client=http_client,
        )
        try:
            if svc_token:
                await rpc.ensure_fresh_token()
            loop = HarnessLoop(
                settings=settings,
                pg=pg,
                llm=llm,
                rpc=rpc,
                publish_event=publish_event,
                skill_cache=skill_cache,
                sandbox=sandbox,
            )
            job = RunJob(
                run_id=run_id,
                thread_id=thread_id,
                project_id=msg.project_id,
                user_id=msg.user_id,
                prompt=prompt,
                principal_token=rpc.token,
                batch_id=msg.batch_id,
                budget=RunBudget(),
                idempotency_key=f"batch:{msg.batch_id}:{msg.item_id}",
            )
            outcome = await loop.execute(job)
        finally:
            await rpc.close()

        if outcome == "completed":
            await pg.complete_batch_item(
                msg.item_id, run_id=run_id, result_json={"outcome": outcome, "run_id": run_id}
            )
            await redis_client.xack(STREAM_HARNESS_BATCH, GROUP_HARNESS_WORKERS, entry_id)
            return "completed"
        if outcome == "cancelled":
            await pg.fail_batch_item(msg.item_id, error="run cancelled", retryable=False)
            await redis_client.xack(STREAM_HARNESS_BATCH, GROUP_HARNESS_WORKERS, entry_id)
            return "cancelled"
        raise RuntimeError(f"batch run ended with outcome={outcome}")
    except Exception as exc:
        err = str(exc)[:500]
        updated, _batch = await pg.fail_batch_item(msg.item_id, error=err, retryable=True)
        if updated is not None and updated.get("status") == "dlq":
            await _send_batch_dlq(redis_client, entry_id, fields, err)
            await redis_client.xack(STREAM_HARNESS_BATCH, GROUP_HARNESS_WORKERS, entry_id)
            return "dlq"
        # Re-enqueue without holding the worker semaphore slot; duplicate deliveries are safely
        # ignored by `claim_batch_item()`.
        await _requeue_batch_entry(redis_client, raw)
        await redis_client.xack(STREAM_HARNESS_BATCH, GROUP_HARNESS_WORKERS, entry_id)
        return "retrying"

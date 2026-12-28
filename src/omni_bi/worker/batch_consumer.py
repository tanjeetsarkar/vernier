"""Redis Streams consumer for Core worker batch items (`bulk_ingest`, `bulk_transform`)."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from omni_bi.redact import redact_text
from omni_bi.store.redis_setup import (
    GROUP_CORE_WORKERS,
    STREAM_CORE_WORKER,
    STREAM_DLQ,
    ensure_redis_streams,
)
from vernier_contracts.batches import BatchSubJobMessage

log = logging.getLogger(__name__)


def _to_str(val: Any) -> str:
    return val.decode("utf-8") if isinstance(val, bytes) else str(val)


async def _send_dlq(redis_client: Any, entry_id: str, fields: dict[str, str], error: str) -> None:
    await redis_client.xadd(
        STREAM_DLQ,
        {
            "origin_stream": STREAM_CORE_WORKER,
            "origin_entry_id": entry_id,
            "payload": json.dumps(fields, separators=(",", ":")),
            "error": error[:1000],
        },
        maxlen=10_000,
        approximate=True,
    )


async def process_core_batch_entry(
    *,
    services: Any,
    redis_client: Any,
    entry_id: str,
    fields: dict[str, str],
) -> str:
    """Process one `bulk_ingest` or `bulk_transform` stream entry with retry and DLQ isolation."""
    raw = fields.get("subjob")
    if not raw:
        await _send_dlq(redis_client, entry_id, fields, "missing subjob field")
        await redis_client.xack(STREAM_CORE_WORKER, GROUP_CORE_WORKERS, entry_id)
        return "dlq"
    try:
        msg = BatchSubJobMessage.model_validate_json(raw)
    except Exception as exc:
        await _send_dlq(redis_client, entry_id, fields, f"invalid subjob payload: {exc}")
        await redis_client.xack(STREAM_CORE_WORKER, GROUP_CORE_WORKERS, entry_id)
        return "dlq"

    claimed, deferred = await services.store.claim_batch_item(msg.item_id)
    if deferred:
        return "deferred"
    if claimed is None:
        await redis_client.xack(STREAM_CORE_WORKER, GROUP_CORE_WORKERS, entry_id)
        return "skipped"

    try:
        if msg.job_type == "bulk_ingest":
            ingestor = str(msg.payload_json.get("ingestor") or "")
            params = msg.payload_json.get("params")
            if not ingestor or not isinstance(params, dict):
                raise ValueError("bulk_ingest item requires 'ingestor' and dict 'params'")
            resp = await services.ingest(ingestor, params, project_id=msg.project_id)
            result: dict[str, Any] = {
                "datasets": [d.id for d in resp.datasets],
                "documents": [d.id for d in resp.documents],
            }
        elif msg.job_type == "bulk_transform":
            transform_name = str(msg.payload_json.get("transform") or "")
            seed = msg.payload_json.get("seed")
            if not transform_name or not isinstance(seed, dict):
                raise ValueError("bulk_transform item requires 'transform' and dict 'seed'")
            if hasattr(services, "run_transform"):
                t_res = await services.run_transform(
                    transform_name, seed, project_id=msg.project_id
                )
                result = {"ok": True, "transform": transform_name, "result": t_res}
            else:
                result = {"ok": True, "transform": transform_name, "seed": seed, "queued": True}
        else:
            raise ValueError(f"unsupported Core worker job_type: {msg.job_type}")
    except ValueError as exc:
        safe = redact_text(str(exc), 500)
        await services.store.fail_batch_item(msg.item_id, error=safe, retryable=False)
        await _send_dlq(redis_client, entry_id, fields, safe)
        await redis_client.xack(STREAM_CORE_WORKER, GROUP_CORE_WORKERS, entry_id)
        return "dlq"
    except Exception as exc:
        safe = redact_text(str(exc), 500)
        updated, _batch = await services.store.fail_batch_item(msg.item_id, error=safe, retryable=True)
        if updated is not None and updated.status == "dlq":
            await _send_dlq(redis_client, entry_id, fields, safe)
            await redis_client.xack(STREAM_CORE_WORKER, GROUP_CORE_WORKERS, entry_id)
            return "dlq"
        # Retry with bounded exponential backoff on a fresh entry.
        backoff = min(30.0, 0.5 * (2 ** max(0, (updated.attempts - 1) if updated else 0)))
        await asyncio.sleep(backoff)
        await redis_client.xadd(STREAM_CORE_WORKER, {"subjob": raw}, maxlen=50_000, approximate=True)
        await redis_client.xack(STREAM_CORE_WORKER, GROUP_CORE_WORKERS, entry_id)
        return "retrying"

    await services.store.complete_batch_item(msg.item_id, result_json=result)
    await redis_client.xack(STREAM_CORE_WORKER, GROUP_CORE_WORKERS, entry_id)
    return "completed"


async def run_core_batch_loop(
    *,
    services: Any,
    redis_client: Any,
    consumer_name: str,
    stop_event: asyncio.Event,
    block_ms: int = 1000,
) -> None:
    """Continuously drain `vernier:jobs:worker` until `stop_event` is set."""
    await ensure_redis_streams(redis_client)
    while not stop_event.is_set():
        resp = await redis_client.xreadgroup(
            GROUP_CORE_WORKERS,
            consumer_name,
            {STREAM_CORE_WORKER: ">"},
            count=1,
            block=block_ms,
        )
        if not resp:
            continue
        for _stream, messages in resp:
            for raw_id, raw_fields in messages:
                eid = _to_str(raw_id)
                fields = {_to_str(k): _to_str(v) for k, v in raw_fields.items()}
                try:
                    await process_core_batch_entry(
                        services=services,
                        redis_client=redis_client,
                        entry_id=eid,
                        fields=fields,
                    )
                except Exception:
                    log.exception("Core batch entry %s failed unexpectedly", eid)

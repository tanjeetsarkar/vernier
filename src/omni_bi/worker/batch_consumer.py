"""Redis Streams consumer for Core worker batch items (`bulk_ingest`)."""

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
from vernier_contracts.streams import decode_stream_fields, decode_stream_value

log = logging.getLogger(__name__)


async def _delivery_count(redis_client: Any, entry_id: str) -> int:
    try:
        rows = await redis_client.xpending_range(
            STREAM_CORE_WORKER,
            GROUP_CORE_WORKERS,
            min=entry_id,
            max=entry_id,
            count=1,
        )
        if rows:
            return int(rows[0].get("times_delivered", 1))
    except Exception:
        pass
    return 1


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
    max_deliveries: int = 5,
) -> str:
    """Process one `bulk_ingest` stream entry with bounded retry, defer reclaim, and DLQ."""
    deliveries = await _delivery_count(redis_client, entry_id)
    if deliveries > max_deliveries:
        err = f"exceeded max deliveries ({max_deliveries})"
        await _send_dlq(redis_client, entry_id, fields, err)
        await redis_client.xack(STREAM_CORE_WORKER, GROUP_CORE_WORKERS, entry_id)
        return "dlq"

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
        # Leave un-ACKed for XAUTOCLAIM reclaim once an active slot frees.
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
        updated, _batch = await services.store.fail_batch_item(
            msg.item_id, error=safe, retryable=True
        )
        if updated is not None and updated.status == "dlq":
            await _send_dlq(redis_client, entry_id, fields, safe)
            await redis_client.xack(STREAM_CORE_WORKER, GROUP_CORE_WORKERS, entry_id)
            return "dlq"
        # Re-enqueue without blocking the consumer loop; duplicates are deduped by `claim_batch_item()`.
        await redis_client.xadd(STREAM_CORE_WORKER, {"subjob": raw}, maxlen=50_000, approximate=True)
        await redis_client.xack(STREAM_CORE_WORKER, GROUP_CORE_WORKERS, entry_id)
        return "retrying"

    await services.store.complete_batch_item(msg.item_id, result_json=result)
    await redis_client.xack(STREAM_CORE_WORKER, GROUP_CORE_WORKERS, entry_id)
    return "completed"


async def reap_core_batch_once(
    *,
    services: Any,
    redis_client: Any,
    consumer_name: str,
    min_idle_ms: int = 10_000,
    max_deliveries: int = 5,
) -> list[str]:
    """Reclaim deferred or crashed `vernier:jobs:worker` entries via `XAUTOCLAIM`."""
    res = await redis_client.xautoclaim(
        STREAM_CORE_WORKER,
        GROUP_CORE_WORKERS,
        consumer_name,
        min_idle_time=min_idle_ms,
        start_id="0-0",
        count=10,
    )
    messages = res[1] if len(res) > 1 else []
    outcomes: list[str] = []
    for raw_id, raw_fields in messages:
        if raw_fields is None:
            continue
        eid = decode_stream_value(raw_id)
        fields = decode_stream_fields(raw_fields)
        try:
            outcomes.append(
                await process_core_batch_entry(
                    services=services,
                    redis_client=redis_client,
                    entry_id=eid,
                    fields=fields,
                    max_deliveries=max_deliveries,
                )
            )
        except Exception:
            log.exception("Core batch reclaim failed on entry %s", eid)
    return outcomes


async def run_core_batch_loop(
    *,
    services: Any,
    redis_client: Any,
    consumer_name: str,
    stop_event: asyncio.Event,
    block_ms: int = 1000,
    claim_idle_ms: int = 10_000,
    reap_interval_seconds: float = 5.0,
    max_deliveries: int = 5,
) -> None:
    """Continuously drain and reap `vernier:jobs:worker` until `stop_event` is set."""
    await ensure_redis_streams(redis_client)
    loop = asyncio.get_running_loop()
    next_reap = loop.time() + reap_interval_seconds
    while not stop_event.is_set():
        if loop.time() >= next_reap:
            next_reap = loop.time() + reap_interval_seconds
            try:
                await reap_core_batch_once(
                    services=services,
                    redis_client=redis_client,
                    consumer_name=consumer_name,
                    min_idle_ms=claim_idle_ms,
                    max_deliveries=max_deliveries,
                )
            except Exception as exc:
                log.warning("Core batch XAUTOCLAIM reap failed: %s", exc)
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
                eid = decode_stream_value(raw_id)
                fields = decode_stream_fields(raw_fields)
                try:
                    await process_core_batch_entry(
                        services=services,
                        redis_client=redis_client,
                        entry_id=eid,
                        fields=fields,
                        max_deliveries=max_deliveries,
                    )
                except Exception:
                    log.exception("Core batch entry %s failed unexpectedly", eid)

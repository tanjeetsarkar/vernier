"""Redis Streams & Pub/Sub topology constants and idempotent consumer-group bootstrap."""

from __future__ import annotations

from typing import Any

from redis.exceptions import ResponseError

STREAM_HARNESS_RUN = "vernier:jobs:harness:run"
STREAM_HARNESS_BATCH = "vernier:jobs:harness:batch"
STREAM_CORE_WORKER = "vernier:jobs:worker"
STREAM_LEARNING_COMPLETED = "vernier:learning:completed"
STREAM_DLQ = "vernier:jobs:dlq"

GROUP_HARNESS_WORKERS = "harness-workers"
GROUP_CORE_WORKERS = "core-workers"
GROUP_REFLECTOR_WORKERS = "reflector-workers"

CHANNEL_RUN_EVENTS_PREFIX = "vernier:events:run:"
CHANNEL_PLUGINS_RELOADED = "vernier:control:plugins:reloaded"

STREAM_CONSUMER_GROUPS: tuple[tuple[str, str], ...] = (
    (STREAM_HARNESS_RUN, GROUP_HARNESS_WORKERS),
    (STREAM_HARNESS_BATCH, GROUP_HARNESS_WORKERS),
    (STREAM_CORE_WORKER, GROUP_CORE_WORKERS),
    (STREAM_LEARNING_COMPLETED, GROUP_REFLECTOR_WORKERS),
)


def run_event_channel(run_id: str) -> str:
    """Pub/Sub channel carrying live `RunEvent` JSON frames for `run_id`."""
    return f"{CHANNEL_RUN_EVENTS_PREFIX}{run_id}"


async def ensure_redis_streams(client: Any) -> None:
    """Idempotently create all Vernier Redis Streams and consumer groups (`MKSTREAM`)."""
    for stream, group in STREAM_CONSUMER_GROUPS:
        try:
            await client.xgroup_create(stream, group, id="0", mkstream=True)
        except ResponseError as exc:
            if "BUSYGROUP" not in str(exc):
                raise

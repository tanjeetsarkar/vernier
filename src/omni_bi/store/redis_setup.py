"""Redis Streams & Pub/Sub topology re-exports and idempotent consumer-group bootstrap."""

from __future__ import annotations

from typing import Any

from redis.exceptions import ResponseError

from vernier_contracts.streams import (
    CHANNEL_PLUGINS_RELOADED,
    CHANNEL_RUN_EVENTS_PREFIX,
    CHANNEL_SETTINGS_UPDATED,
    GROUP_CORE_WORKERS,
    GROUP_HARNESS_WORKERS,
    GROUP_REFLECTOR_WORKERS,
    STREAM_CONSUMER_GROUPS,
    STREAM_CORE_WORKER,
    STREAM_DLQ,
    STREAM_HARNESS_BATCH,
    STREAM_HARNESS_RUN,
    STREAM_LEARNING_COMPLETED,
    run_event_channel,
)

__all__ = [
    "CHANNEL_PLUGINS_RELOADED",
    "CHANNEL_RUN_EVENTS_PREFIX",
    "CHANNEL_SETTINGS_UPDATED",
    "GROUP_CORE_WORKERS",
    "GROUP_HARNESS_WORKERS",
    "GROUP_REFLECTOR_WORKERS",
    "STREAM_CONSUMER_GROUPS",
    "STREAM_CORE_WORKER",
    "STREAM_DLQ",
    "STREAM_HARNESS_BATCH",
    "STREAM_HARNESS_RUN",
    "STREAM_LEARNING_COMPLETED",
    "ensure_redis_streams",
    "run_event_channel",
]


async def ensure_redis_streams(client: Any) -> None:
    """Idempotently create all Vernier Redis Streams and consumer groups (`MKSTREAM`)."""
    for stream, group in STREAM_CONSUMER_GROUPS:
        try:
            await client.xgroup_create(stream, group, id="0", mkstream=True)
        except ResponseError as exc:
            if "BUSYGROUP" not in str(exc):
                raise

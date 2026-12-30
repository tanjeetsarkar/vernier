"""Canonical Redis Streams & Pub/Sub topology constants shared by Core and Harness."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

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
CHANNEL_SETTINGS_UPDATED = "vernier:control:settings:updated"

STREAM_CONSUMER_GROUPS: tuple[tuple[str, str], ...] = (
    (STREAM_HARNESS_RUN, GROUP_HARNESS_WORKERS),
    (STREAM_HARNESS_BATCH, GROUP_HARNESS_WORKERS),
    (STREAM_CORE_WORKER, GROUP_CORE_WORKERS),
    (STREAM_LEARNING_COMPLETED, GROUP_REFLECTOR_WORKERS),
)


def decode_stream_value(value: Any) -> str:
    """Decode Redis byte strings to UTF-8 strings."""
    return value.decode("utf-8") if isinstance(value, bytes) else str(value)


def decode_stream_fields(raw_fields: Mapping[Any, Any]) -> dict[str, str]:
    """Normalize a Redis Stream entry field mapping to `dict[str, str]`."""
    return {decode_stream_value(k): decode_stream_value(v) for k, v in raw_fields.items()}


def run_event_channel(run_id: str) -> str:
    """Pub/Sub channel carrying live `RunEvent` JSON frames for `run_id`."""
    return f"{CHANNEL_RUN_EVENTS_PREFIX}{run_id}"

"""Distributed EventBus over Redis Pub/Sub + Streams helpers for multi-replica Vernier."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from typing import Any

from pydantic import BaseModel

from omni_bi.models import EventType, RunEvent
from omni_bi.store.base import MetadataStore
from omni_bi.store.redis_setup import (
    STREAM_DLQ,
    ensure_redis_streams,
    run_event_channel,
)

log = logging.getLogger(__name__)


class RedisEventBus:
    """Persist-then-publish run event bus backed by Postgres/SQLite + Redis Pub/Sub."""

    def __init__(
        self,
        store: MetadataStore,
        redis_client: Any,
        *,
        stream_maxlen: int = 50_000,
    ) -> None:
        self.store = store
        self.redis = redis_client
        self.stream_maxlen = stream_maxlen

    async def initialize(self) -> None:
        """Ensure required Redis Streams and consumer groups exist."""
        await ensure_redis_streams(self.redis)

    async def ping(self) -> bool:
        try:
            return bool(await self.redis.ping())
        except Exception:
            return False

    async def publish(
        self, run_id: str, event_type: EventType, payload: BaseModel | dict[str, Any]
    ) -> RunEvent:
        data = payload.model_dump(mode="json") if isinstance(payload, BaseModel) else payload
        event = await self.store.append_event(run_id, event_type, data)
        body = json.dumps(event.model_dump(mode="json"), separators=(",", ":"))
        await self.redis.publish(run_event_channel(run_id), body)
        return event

    @asynccontextmanager
    async def subscribe(self, run_id: str) -> AsyncIterator[asyncio.Queue[RunEvent]]:
        channel = run_event_channel(run_id)
        pubsub = self.redis.pubsub()
        await pubsub.subscribe(channel)
        queue: asyncio.Queue[RunEvent] = asyncio.Queue()

        async def _reader() -> None:
            while True:
                msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
                if msg is None:
                    await asyncio.sleep(0.01)
                    continue
                if msg.get("type") != "message":
                    continue
                raw = msg.get("data")
                if isinstance(raw, bytes):
                    raw = raw.decode("utf-8")
                if isinstance(raw, str):
                    try:
                        queue.put_nowait(RunEvent.model_validate_json(raw))
                    except Exception:
                        log.warning("Ignored malformed Redis RunEvent on %s", channel)

        task = asyncio.create_task(_reader(), name=f"redis-sub:{run_id}")
        try:
            yield queue
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
            with suppress(Exception):
                await pubsub.unsubscribe(channel)
            with suppress(Exception):
                await pubsub.aclose()

    async def publish_control(self, channel: str, payload: BaseModel | dict[str, Any]) -> int:
        data = payload.model_dump(mode="json") if isinstance(payload, BaseModel) else payload
        body = json.dumps(data, separators=(",", ":"))
        return int(await self.redis.publish(channel, body))

    @asynccontextmanager
    async def subscribe_control(self, channel: str) -> AsyncIterator[asyncio.Queue[dict[str, Any]]]:
        pubsub = self.redis.pubsub()
        await pubsub.subscribe(channel)
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()

        async def _reader() -> None:
            while True:
                msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
                if msg is None:
                    await asyncio.sleep(0.01)
                    continue
                if msg.get("type") != "message":
                    continue
                raw = msg.get("data")
                if isinstance(raw, bytes):
                    raw = raw.decode("utf-8")
                if isinstance(raw, str):
                    try:
                        parsed = json.loads(raw)
                        if isinstance(parsed, dict):
                            queue.put_nowait(parsed)
                    except json.JSONDecodeError:
                        log.warning("Ignored malformed Redis control payload on %s", channel)

        task = asyncio.create_task(_reader(), name=f"redis-ctrl:{channel}")
        try:
            yield queue
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
            with suppress(Exception):
                await pubsub.unsubscribe(channel)
            with suppress(Exception):
                await pubsub.aclose()

    async def enqueue_stream(
        self, stream: str, fields: dict[str, Any], *, maxlen: int | None = None
    ) -> str:
        """Append a JSON-encoded job entry to a Redis Stream."""
        encoded = {
            k: json.dumps(v, separators=(",", ":")) if not isinstance(v, str) else v
            for k, v in fields.items()
        }
        entry_id = await self.redis.xadd(
            stream,
            encoded,
            maxlen=maxlen if maxlen is not None else self.stream_maxlen,
            approximate=True,
        )
        return entry_id.decode("utf-8") if isinstance(entry_id, bytes) else str(entry_id)

    async def read_group(
        self,
        stream: str,
        group: str,
        consumer: str,
        *,
        count: int = 1,
        block_ms: int = 1000,
    ) -> list[tuple[str, dict[str, str]]]:
        """Claim new entries from a consumer group via `XREADGROUP`."""
        response = await self.redis.xreadgroup(
            group, consumer, {stream: ">"}, count=count, block=block_ms
        )
        return _normalize_stream_entries(response)

    async def ack(self, stream: str, group: str, entry_id: str) -> int:
        return int(await self.redis.xack(stream, group, entry_id))

    async def autoclaim(
        self,
        stream: str,
        group: str,
        consumer: str,
        *,
        min_idle_ms: int = 120_000,
        count: int = 10,
    ) -> list[tuple[str, dict[str, str]]]:
        """Reclaim stalled pending entries from crashed consumers via `XAUTOCLAIM`."""
        result = await self.redis.xautoclaim(
            stream, group, consumer, min_idle_time=min_idle_ms, start_id="0-0", count=count
        )
        raw_messages = result[1] if len(result) > 1 else []
        out: list[tuple[str, dict[str, str]]] = []
        for entry_id, raw_fields in raw_messages:
            if raw_fields is None:
                continue
            out.append((_to_str(entry_id), {_to_str(k): _to_str(v) for k, v in raw_fields.items()}))
        return out

    async def send_to_dlq(self, origin_stream: str, entry_id: str, fields: dict[str, Any], error: str) -> str:
        """Quarantine a poison-pill stream message into `vernier:jobs:dlq`."""
        return await self.enqueue_stream(
            STREAM_DLQ,
            {
                "origin_stream": origin_stream,
                "origin_entry_id": entry_id,
                "payload": fields,
                "error": error[:1000],
            },
            maxlen=10_000,
        )

    async def close(self) -> None:
        with suppress(Exception):
            await self.redis.aclose()


def _to_str(value: Any) -> str:
    return value.decode("utf-8") if isinstance(value, bytes) else str(value)


def _normalize_stream_entries(response: Any) -> list[tuple[str, dict[str, str]]]:
    if not response:
        return []
    entries: list[tuple[str, dict[str, str]]] = []
    for _stream_name, messages in response:
        for entry_id, raw_fields in messages:
            entries.append(
                (_to_str(entry_id), {_to_str(k): _to_str(v) for k, v in raw_fields.items()})
            )
    return entries

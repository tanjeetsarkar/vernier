"""Redis Streams consumer group orchestrator with `XAUTOCLAIM`, DLQ, batch fan-out, and Reflector."""

from __future__ import annotations

import asyncio
import json
import logging
from contextlib import suppress
from typing import Any

from redis.exceptions import ResponseError

from vernier_contracts.batches import LearningCompletedEvent
from vernier_contracts.jobs import RunJob
from vernier_contracts.streams import (
    CHANNEL_PLUGINS_RELOADED,
    CHANNEL_RUN_EVENTS_PREFIX,
    CHANNEL_SETTINGS_UPDATED,
    GROUP_HARNESS_WORKERS,
    STREAM_CONSUMER_GROUPS,
    STREAM_DLQ,
    STREAM_HARNESS_BATCH,
    STREAM_HARNESS_RUN,
    STREAM_LEARNING_COMPLETED,
    decode_stream_fields,
    decode_stream_value,
)
from vernier_harness.batch_runner import process_batch_entry
from vernier_harness.config import HarnessResearchLimits, HarnessSettings, merge_runtime_limits
from vernier_harness.llm import HarnessLLMClient
from vernier_harness.loop import CheckpointHook, HarnessLoop
from vernier_harness.pg_store import HarnessPgStore
from vernier_harness.reflector import ReflectorWorker
from vernier_harness.skills_runtime import SandboxClient, SkillRegistryCache
from vernier_harness.tools import CoreRpcClient

log = logging.getLogger(__name__)


async def ensure_harness_stream(redis_client: Any) -> None:
    for stream, group in STREAM_CONSUMER_GROUPS:
        try:
            await redis_client.xgroup_create(stream, group, id="0", mkstream=True)
        except ResponseError as exc:
            if "BUSYGROUP" not in str(exc):
                raise


class HarnessOrchestrator:
    """Claims `RunJob`/`BatchSubJob` entries, drives `HarnessLoop`, hot-reloads skills, and reflects."""

    def __init__(
        self,
        *,
        settings: HarnessSettings,
        pg: HarnessPgStore,
        redis_client: Any,
        llm: HarnessLLMClient,
        http_client: Any | None = None,
        on_after_checkpoint: CheckpointHook | None = None,
        sandbox: SandboxClient | None = None,
        skill_cache: SkillRegistryCache | None = None,
    ) -> None:
        self.settings = settings
        self.pg = pg
        self.redis = redis_client
        self.llm = llm
        self._http_client = http_client
        self._on_after_checkpoint = on_after_checkpoint
        self._owns_sandbox = sandbox is None and bool(settings.sandbox_url)
        self.sandbox = sandbox or (
            SandboxClient(
                base_url=settings.sandbox_url,
                timeout_seconds=settings.sandbox_timeout_seconds,
            )
            if settings.sandbox_url
            else None
        )
        self.skill_cache = skill_cache or SkillRegistryCache(
            pg=pg, cache_dir=settings.plugin_cache_dir, sandbox=self.sandbox
        )
        self.reflector = ReflectorWorker(
            pg=pg,
            redis_client=redis_client,
            consumer_name=settings.pod_name,
            claim_idle_ms=settings.redis_claim_idle_ms,
            reap_interval_seconds=settings.redis_reap_interval_seconds,
            max_deliveries=settings.redis_max_deliveries,
        )
        self._stop = asyncio.Event()
        self._sem = asyncio.Semaphore(settings.harness_concurrency)
        self._active: set[asyncio.Task[None]] = set()
        self._reaper_task: asyncio.Task[None] | None = None
        self._reload_task: asyncio.Task[None] | None = None
        self._settings_reload_task: asyncio.Task[None] | None = None
        self._reflector_task: asyncio.Task[None] | None = None
        self._live_limits: HarnessResearchLimits = settings.load_agents_policy()

    async def refresh_runtime_limits(self, *, reason: str = "startup") -> HarnessResearchLimits:
        """Reload non-secret operational limits from DB `runtime_settings` with zero restart."""
        base = self.settings.load_agents_policy()
        db_values = await self.pg.get_runtime_limits()
        self._live_limits = merge_runtime_limits(base, db_values)
        if self.sandbox is not None:
            self.sandbox.timeout_seconds = self._live_limits.sandbox_timeout_seconds
        log.info(
            "settings.reloaded reason=%s max_steps=%d max_tool_calls=%d max_tokens=%d "
            "llm_timeout_seconds=%.1f sandbox_timeout_seconds=%.1f",
            reason,
            self._live_limits.max_steps,
            self._live_limits.max_tool_calls,
            self._live_limits.max_tokens,
            self._live_limits.llm_timeout_seconds,
            self._live_limits.sandbox_timeout_seconds,
        )
        return self._live_limits

    async def publish_event(self, run_id: str, event_type: str, payload: dict[str, Any]) -> None:
        event = await self.pg.append_event(run_id, event_type, payload)
        channel = f"{CHANNEL_RUN_EVENTS_PREFIX}{run_id}"
        await self.redis.publish(channel, json.dumps(event, separators=(",", ":"), default=str))

    def request_stop(self) -> None:
        self._stop.set()

    async def _delivery_count(self, stream: str, entry_id: str) -> int:
        try:
            rows = await self.redis.xpending_range(
                stream,
                GROUP_HARNESS_WORKERS,
                min=entry_id,
                max=entry_id,
                count=1,
            )
            if rows:
                return int(rows[0].get("times_delivered", 1))
        except Exception:
            pass
        return 1

    async def _send_dlq(
        self, stream: str, entry_id: str, fields: dict[str, str], error: str
    ) -> None:
        await self.redis.xadd(
            STREAM_DLQ,
            {
                "origin_stream": stream,
                "origin_entry_id": entry_id,
                "payload": json.dumps(fields, separators=(",", ":")),
                "error": error[:1000],
            },
            maxlen=10_000,
            approximate=True,
        )

    async def process_entry(self, entry_id: str, fields: dict[str, str]) -> str:
        """Process one `vernier:jobs:harness:run` stream entry."""
        deliveries = await self._delivery_count(STREAM_HARNESS_RUN, entry_id)
        if deliveries > self.settings.redis_max_deliveries:
            err = f"exceeded max deliveries ({self.settings.redis_max_deliveries})"
            await self._send_dlq(STREAM_HARNESS_RUN, entry_id, fields, err)
            try:
                raw_job = json.loads(fields.get("job", "{}"))
                run_id = str(raw_job.get("run_id") or "")
                if run_id:
                    await self.pg.update_run_state(run_id, status="failed", error=err)
                    await self.publish_event(run_id, "run_failed", {"error": err})
            except Exception:
                pass
            await self.redis.xack(STREAM_HARNESS_RUN, GROUP_HARNESS_WORKERS, entry_id)
            return "dlq"

        job = RunJob.model_validate_json(fields["job"])
        svc_token = (
            self.settings.internal_service_token.get_secret_value()
            if self.settings.internal_service_token is not None
            else None
        )
        rpc = CoreRpcClient(
            base_url=self.settings.core_internal_url,
            principal_token=job.principal_token,
            run_id=job.run_id,
            service_token=svc_token,
            timeout_seconds=self.settings.core_rpc_timeout_seconds,
            http_client=self._http_client,
        )
        try:
            loop = HarnessLoop(
                settings=self.settings,
                pg=self.pg,
                llm=self.llm,
                rpc=rpc,
                publish_event=self.publish_event,
                on_after_checkpoint=self._on_after_checkpoint,
                skill_cache=self.skill_cache,
                sandbox=self.sandbox,
                live_limits=self._live_limits,
            )
            outcome = await loop.execute(job)
        finally:
            await rpc.close()

        if outcome == "completed":
            ev = LearningCompletedEvent(
                run_id=job.run_id, project_id=job.project_id, trigger="run_completed"
            )
            await self.redis.xadd(
                STREAM_LEARNING_COMPLETED,
                {
                    "run_id": job.run_id,
                    "project_id": job.project_id,
                    "event": ev.model_dump_json(),
                },
                maxlen=20_000,
                approximate=True,
            )
        await self.redis.xack(STREAM_HARNESS_RUN, GROUP_HARNESS_WORKERS, entry_id)
        return outcome

    async def process_batch_entry(self, entry_id: str, fields: dict[str, str]) -> str:
        deliveries = await self._delivery_count(STREAM_HARNESS_BATCH, entry_id)
        if deliveries > self.settings.redis_max_deliveries:
            err = f"exceeded max deliveries ({self.settings.redis_max_deliveries})"
            await self._send_dlq(STREAM_HARNESS_BATCH, entry_id, fields, err)
            await self.redis.xack(STREAM_HARNESS_BATCH, GROUP_HARNESS_WORKERS, entry_id)
            return "dlq"
        return await process_batch_entry(
            settings=self.settings,
            pg=self.pg,
            redis_client=self.redis,
            llm=self.llm,
            publish_event=self.publish_event,
            skill_cache=self.skill_cache,
            sandbox=self.sandbox,
            http_client=self._http_client,
            entry_id=entry_id,
            fields=fields,
        )

    async def reap_once(self, *, min_idle_ms: int | None = None) -> list[str]:
        idle = min_idle_ms if min_idle_ms is not None else self.settings.redis_claim_idle_ms
        outcomes: list[str] = []
        streams = [STREAM_HARNESS_RUN]
        if self.settings.batch_enabled:
            streams.append(STREAM_HARNESS_BATCH)
        for stream in streams:
            res = await self.redis.xautoclaim(
                stream,
                GROUP_HARNESS_WORKERS,
                self.settings.pod_name,
                min_idle_time=idle,
                start_id="0-0",
                count=10,
            )
            messages = res[1] if len(res) > 1 else []
            for raw_id, raw_fields in messages:
                if raw_fields is None:
                    continue
                eid = decode_stream_value(raw_id)
                fields = decode_stream_fields(raw_fields)
                try:
                    if stream == STREAM_HARNESS_RUN:
                        outcomes.append(await self.process_entry(eid, fields))
                    else:
                        outcomes.append(await self.process_batch_entry(eid, fields))
                except Exception:
                    log.exception("Failed reclaiming %s entry %s; continuing", stream, eid)
        return outcomes

    async def _reap_dispatch_once(self) -> None:
        """Schedule reclaimed entries through `_sem` so one long run cannot block reaping."""
        idle = self.settings.redis_claim_idle_ms
        streams = [STREAM_HARNESS_RUN]
        if self.settings.batch_enabled:
            streams.append(STREAM_HARNESS_BATCH)
        for stream in streams:
            res = await self.redis.xautoclaim(
                stream,
                GROUP_HARNESS_WORKERS,
                self.settings.pod_name,
                min_idle_time=idle,
                start_id="0-0",
                count=10,
            )
            messages = res[1] if len(res) > 1 else []
            for raw_id, raw_fields in messages:
                if raw_fields is None:
                    continue
                eid = decode_stream_value(raw_id)
                fields = decode_stream_fields(raw_fields)
                task = asyncio.create_task(
                    self._run_guarded(stream, eid, fields),
                    name=f"harness-reap:{stream}:{eid}",
                )
                self._active.add(task)
                task.add_done_callback(self._active.discard)

    async def _reap_loop(self) -> None:
        while not self._stop.is_set():
            try:
                await asyncio.wait_for(
                    self._stop.wait(), timeout=self.settings.redis_reap_interval_seconds
                )
                return
            except TimeoutError:
                try:
                    await self._reap_dispatch_once()
                except Exception as exc:
                    log.warning("XAUTOCLAIM reap failed: %s", exc)

    async def _run_guarded(self, stream: str, entry_id: str, fields: dict[str, str]) -> None:
        async with self._sem:
            try:
                if stream == STREAM_HARNESS_RUN:
                    await self.process_entry(entry_id, fields)
                else:
                    await self.process_batch_entry(entry_id, fields)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Harness %s entry %s failed unexpectedly", stream, entry_id)

    async def _plugin_reload_loop(self) -> None:
        pubsub = self.redis.pubsub()
        await pubsub.subscribe(CHANNEL_PLUGINS_RELOADED)
        try:
            while not self._stop.is_set():
                msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
                if msg is None:
                    await asyncio.sleep(0.05)
                    continue
                if msg.get("type") != "message":
                    continue
                raw = msg.get("data")
                if isinstance(raw, bytes):
                    raw = raw.decode("utf-8")
                if isinstance(raw, str):
                    try:
                        payload = json.loads(raw)
                        if isinstance(payload, dict):
                            await self.skill_cache.handle_reload_event(payload)
                    except Exception as exc:
                        log.warning("Ignored malformed plugin reload message: %s", exc)
        finally:
            with suppress(Exception):
                await pubsub.unsubscribe(CHANNEL_PLUGINS_RELOADED)
            with suppress(Exception):
                await pubsub.aclose()

    async def _settings_reload_loop(self) -> None:
        backoff = 1.0
        poll_interval = 30.0
        while not self._stop.is_set():
            pubsub = self.redis.pubsub()
            try:
                await pubsub.subscribe(CHANNEL_SETTINGS_UPDATED)
                backoff = 1.0
                await self.refresh_runtime_limits(reason="subscribe")
                last_poll = asyncio.get_running_loop().time()
                while not self._stop.is_set():
                    msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
                    now = asyncio.get_running_loop().time()
                    if msg is None:
                        if now - last_poll >= poll_interval:
                            await self.refresh_runtime_limits(reason="poll")
                            last_poll = now
                        else:
                            await asyncio.sleep(0.05)
                        continue
                    if msg.get("type") != "message":
                        continue
                    raw = msg.get("data")
                    category: str | None = None
                    if isinstance(raw, bytes):
                        raw = raw.decode("utf-8")
                    if isinstance(raw, str):
                        try:
                            parsed = json.loads(raw)
                            if isinstance(parsed, dict):
                                category = parsed.get("category")
                        except json.JSONDecodeError:
                            category = None
                    if category in (None, "limits"):
                        await self.refresh_runtime_limits(reason="pubsub")
                        last_poll = now
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if self._stop.is_set():
                    return
                log.warning("Settings reload listener reconnecting: %s", exc)
                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=backoff)
                    return
                except TimeoutError:
                    backoff = min(backoff * 2.0, 15.0)
            finally:
                with suppress(Exception):
                    await pubsub.unsubscribe(CHANNEL_SETTINGS_UPDATED)
                with suppress(Exception):
                    await pubsub.aclose()

    async def run(self) -> None:
        await ensure_harness_stream(self.redis)
        await self.refresh_runtime_limits(reason="startup")
        self._reaper_task = asyncio.create_task(self._reap_loop(), name="harness-reaper")
        if self.settings.plugin_reload_enabled:
            self._reload_task = asyncio.create_task(
                self._plugin_reload_loop(), name="harness-plugin-reload"
            )
        if self.settings.settings_reload_enabled:
            self._settings_reload_task = asyncio.create_task(
                self._settings_reload_loop(), name="harness-settings-reload"
            )
        if self.settings.reflector_enabled:
            self._reflector_task = asyncio.create_task(
                self.reflector.run_loop(self._stop), name="harness-reflector"
            )
        stream_map = {STREAM_HARNESS_RUN: ">"}
        if self.settings.batch_enabled:
            stream_map[STREAM_HARNESS_BATCH] = ">"
        try:
            while not self._stop.is_set():
                if self._sem.locked():
                    await asyncio.sleep(0.05)
                    continue
                resp = await self.redis.xreadgroup(
                    GROUP_HARNESS_WORKERS,
                    self.settings.pod_name,
                    stream_map,
                    count=1,
                    block=self.settings.redis_block_ms,
                )
                if not resp:
                    continue
                for raw_stream, messages in resp:
                    stream_name = decode_stream_value(raw_stream)
                    for raw_id, raw_fields in messages:
                        eid = decode_stream_value(raw_id)
                        fields = decode_stream_fields(raw_fields)
                        task = asyncio.create_task(
                            self._run_guarded(stream_name, eid, fields),
                            name=f"harness:{stream_name}:{eid}",
                        )
                        self._active.add(task)
                        task.add_done_callback(self._active.discard)
        finally:
            self._stop.set()
            for bg in (
                self._reaper_task,
                self._reload_task,
                self._settings_reload_task,
                self._reflector_task,
            ):
                if bg is not None:
                    bg.cancel()
                    with suppress(asyncio.CancelledError):
                        await bg
            if self._active:
                pending = list(self._active)
                try:
                    await asyncio.wait_for(
                        asyncio.gather(*pending, return_exceptions=True), timeout=30.0
                    )
                except TimeoutError:
                    for task in pending:
                        task.cancel()
                    await asyncio.gather(*pending, return_exceptions=True)
            if self._owns_sandbox and self.sandbox is not None:
                await self.sandbox.close()

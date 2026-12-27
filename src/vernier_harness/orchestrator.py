"""Redis Streams consumer group orchestrator with `XAUTOCLAIM`, DLQ, and event publishing."""

from __future__ import annotations

import asyncio
import json
import logging
from contextlib import suppress
from typing import Any

from redis.exceptions import ResponseError

from vernier_contracts.jobs import RunJob
from vernier_harness.config import HarnessSettings
from vernier_harness.llm import HarnessLLMClient
from vernier_harness.loop import CheckpointHook, HarnessLoop
from vernier_harness.pg_store import HarnessPgStore
from vernier_harness.tools import CoreRpcClient

log = logging.getLogger(__name__)

STREAM_HARNESS_RUN = "vernier:jobs:harness:run"
STREAM_LEARNING_COMPLETED = "vernier:learning:completed"
STREAM_DLQ = "vernier:jobs:dlq"
GROUP_HARNESS_WORKERS = "harness-workers"
CHANNEL_RUN_EVENTS_PREFIX = "vernier:events:run:"


def _to_str(val: Any) -> str:
    return val.decode("utf-8") if isinstance(val, bytes) else str(val)


async def ensure_harness_stream(redis_client: Any) -> None:
    for stream, group in ((STREAM_HARNESS_RUN, GROUP_HARNESS_WORKERS),):
        try:
            await redis_client.xgroup_create(stream, group, id="0", mkstream=True)
        except ResponseError as exc:
            if "BUSYGROUP" not in str(exc):
                raise


class HarnessOrchestrator:
    """Claims `RunJob` entries, drives `HarnessLoop`, reclaims crashed entries, and fans out SSE."""

    def __init__(
        self,
        *,
        settings: HarnessSettings,
        pg: HarnessPgStore,
        redis_client: Any,
        llm: HarnessLLMClient,
        http_client: Any | None = None,
        on_after_checkpoint: CheckpointHook | None = None,
    ) -> None:
        self.settings = settings
        self.pg = pg
        self.redis = redis_client
        self.llm = llm
        self._http_client = http_client
        self._on_after_checkpoint = on_after_checkpoint
        self._stop = asyncio.Event()
        self._sem = asyncio.Semaphore(settings.harness_concurrency)
        self._active: set[asyncio.Task[None]] = set()
        self._reaper_task: asyncio.Task[None] | None = None

    async def publish_event(self, run_id: str, event_type: str, payload: dict[str, Any]) -> None:
        event = await self.pg.append_event(run_id, event_type, payload)
        channel = f"{CHANNEL_RUN_EVENTS_PREFIX}{run_id}"
        await self.redis.publish(channel, json.dumps(event, separators=(",", ":"), default=str))

    def request_stop(self) -> None:
        self._stop.set()

    async def _delivery_count(self, entry_id: str) -> int:
        try:
            rows = await self.redis.xpending_range(
                STREAM_HARNESS_RUN,
                GROUP_HARNESS_WORKERS,
                min=entry_id,
                max=entry_id,
                count=1,
            )
            if rows:
                row = rows[0]
                return int(row.get("times_delivered", 1))
        except Exception:
            pass
        return 1

    async def _send_dlq(self, entry_id: str, fields: dict[str, str], error: str) -> None:
        await self.redis.xadd(
            STREAM_DLQ,
            {
                "origin_stream": STREAM_HARNESS_RUN,
                "origin_entry_id": entry_id,
                "payload": json.dumps(fields, separators=(",", ":")),
                "error": error[:1000],
            },
            maxlen=10_000,
            approximate=True,
        )

    async def process_entry(self, entry_id: str, fields: dict[str, str]) -> str:
        """Process one stream entry. Returns outcome (`completed`, `paused_hitl`, `dlq`, ...)."""
        deliveries = await self._delivery_count(entry_id)
        if deliveries > self.settings.redis_max_deliveries:
            err = f"exceeded max deliveries ({self.settings.redis_max_deliveries})"
            await self._send_dlq(entry_id, fields, err)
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
            )
            outcome = await loop.execute(job)
        finally:
            await rpc.close()

        if outcome == "completed":
            await self.redis.xadd(
                STREAM_LEARNING_COMPLETED,
                {"run_id": job.run_id, "project_id": job.project_id},
                maxlen=20_000,
                approximate=True,
            )
        # XACK on completed, paused_hitl (frees slot immediately!), cancelled, or terminal failed.
        await self.redis.xack(STREAM_HARNESS_RUN, GROUP_HARNESS_WORKERS, entry_id)
        return outcome

    async def reap_once(self, *, min_idle_ms: int | None = None) -> list[str]:
        idle = min_idle_ms if min_idle_ms is not None else self.settings.redis_claim_idle_ms
        res = await self.redis.xautoclaim(
            STREAM_HARNESS_RUN,
            GROUP_HARNESS_WORKERS,
            self.settings.pod_name,
            min_idle_time=idle,
            start_id="0-0",
            count=10,
        )
        messages = res[1] if len(res) > 1 else []
        outcomes: list[str] = []
        for raw_id, raw_fields in messages:
            if raw_fields is None:
                continue
            eid = _to_str(raw_id)
            fields = {_to_str(k): _to_str(v) for k, v in raw_fields.items()}
            outcomes.append(await self.process_entry(eid, fields))
        return outcomes

    async def _reap_loop(self) -> None:
        while not self._stop.is_set():
            try:
                await asyncio.wait_for(
                    self._stop.wait(), timeout=self.settings.redis_reap_interval_seconds
                )
                return
            except TimeoutError:
                try:
                    await self.reap_once()
                except Exception as exc:
                    log.warning("XAUTOCLAIM reap failed: %s", exc)

    async def _run_guarded(self, entry_id: str, fields: dict[str, str]) -> None:
        async with self._sem:
            try:
                await self.process_entry(entry_id, fields)
            except asyncio.CancelledError:
                # Leave entry un-ACKed on SIGTERM so another pod reclaims from checkpoint.
                raise
            except Exception:
                log.exception("Harness entry %s failed unexpectedly (left for reclaim)", entry_id)

    async def run(self) -> None:
        await ensure_harness_stream(self.redis)
        self._reaper_task = asyncio.create_task(self._reap_loop(), name="harness-reaper")
        try:
            while not self._stop.is_set():
                if self._sem.locked():
                    await asyncio.sleep(0.05)
                    continue
                resp = await self.redis.xreadgroup(
                    GROUP_HARNESS_WORKERS,
                    self.settings.pod_name,
                    {STREAM_HARNESS_RUN: ">"},
                    count=1,
                    block=self.settings.redis_block_ms,
                )
                if not resp:
                    continue
                for _stream, messages in resp:
                    for raw_id, raw_fields in messages:
                        eid = _to_str(raw_id)
                        fields = {_to_str(k): _to_str(v) for k, v in raw_fields.items()}
                        task = asyncio.create_task(
                            self._run_guarded(eid, fields), name=f"harness-run:{eid}"
                        )
                        self._active.add(task)
                        task.add_done_callback(self._active.discard)
        finally:
            self._stop.set()
            if self._reaper_task is not None:
                self._reaper_task.cancel()
                with suppress(asyncio.CancelledError):
                    await self._reaper_task
            if self._active:
                pending = list(self._active)
                try:
                    await asyncio.wait_for(asyncio.gather(*pending, return_exceptions=True), timeout=30.0)
                except TimeoutError:
                    for task in pending:
                        task.cancel()
                    await asyncio.gather(*pending, return_exceptions=True)

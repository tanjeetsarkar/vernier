"""Background worker loop with periodic heartbeats, retry handling, and graceful SIGTERM drain."""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import socket
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any, Protocol, cast

from omni_bi.models import utcnow
from omni_bi.redact import redact_text
from omni_bi.worker.queue import Job, SQLiteJobQueue
from omni_bi.worker.tasks import TaskRegistry

log = logging.getLogger(__name__)


class HeartbeatStore(Protocol):
    async def set_worker_heartbeat(self, timestamp: datetime) -> None: ...


class WorkerRunner:
    """Consumes jobs from `SQLiteJobQueue`, emits heartbeats, and drains cleanly on stop signals."""

    def __init__(
        self,
        queue: SQLiteJobQueue,
        store: HeartbeatStore,
        tasks: TaskRegistry,
        *,
        worker_id: str | None = None,
        poll_interval: float = 1.0,
        heartbeat_interval: float = 15.0,
        drain_timeout: float = 25.0,
        stale_job_seconds: float = 300.0,
    ) -> None:
        self.queue = queue
        self.store = store
        self.tasks = tasks
        self.worker_id = worker_id or f"{socket.gethostname()}-{os.getpid()}"
        self.poll_interval = poll_interval
        self.heartbeat_interval = heartbeat_interval
        self.drain_timeout = drain_timeout
        self.stale_job_seconds = stale_job_seconds
        self._stop_event = asyncio.Event()
        self._active_task: asyncio.Task[None] | None = None

    def request_stop(self) -> None:
        """Signal the loop to stop claiming new jobs and drain any in-flight job."""
        self._stop_event.set()

    def install_signal_handlers(self, loop: asyncio.AbstractEventLoop | None = None) -> None:
        """Register SIGINT/SIGTERM handlers for graceful shutdown where supported."""
        target = loop or asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                target.add_signal_handler(sig, self.request_stop)
            except (NotImplementedError, RuntimeError):
                continue

    async def _record_heartbeat(self) -> None:
        try:
            await self.store.set_worker_heartbeat(utcnow())
        except Exception as exc:
            log.warning("Worker heartbeat failed: %s", redact_text(str(exc), 200))

    async def _enqueue_due_watches(self) -> None:
        raw_fn = getattr(self.store, "list_due_watches", None)
        if not callable(raw_fn) or self.tasks.get("watch_eval") is None:
            return
        list_due = cast(Callable[[datetime], Awaitable[list[Any]]], raw_fn)
        try:
            due = await list_due(utcnow())
            for watch in due:
                if watch.next_run_at is None:
                    continue
                await self.queue.enqueue(
                    "watch_eval",
                    {"watch_id": watch.watch_id, "project_id": watch.project_id},
                    idempotency_key=f"watch_eval:{watch.watch_id}:{watch.next_run_at.isoformat()}",
                )
        except Exception as exc:
            log.warning("Due watch check failed: %s", redact_text(str(exc), 200))

    async def _heartbeat_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=self.heartbeat_interval)
                return
            except TimeoutError:
                await self._record_heartbeat()

    async def _execute_job(self, job: Job) -> None:
        handler = self.tasks.get(job.task_type)
        if handler is None:
            await self.queue.fail_with_retry(
                job.id, f"unknown task_type: {job.task_type}", retryable=False
            )
            log.error("Job %s failed: unknown task_type=%s", job.id, job.task_type)
            return
        try:
            result = await handler(job)
        except asyncio.CancelledError:
            await self.queue.fail_with_retry(
                job.id, "worker shutdown cancelled in-flight job", retryable=True
            )
            raise
        except Exception as exc:
            safe_error = redact_text(str(exc), 500)
            updated = await self.queue.fail_with_retry(job.id, safe_error, retryable=True)
            log.warning(
                "Job %s (%s) attempt %d ended in %s: %s",
                job.id,
                job.task_type,
                updated.attempts,
                updated.status,
                safe_error,
            )
            return
        await self.queue.complete(job.id, result)
        log.info("Job %s (%s) completed on attempt %d", job.id, job.task_type, job.attempts)

    async def run(self) -> None:
        """Start heartbeats, reclaim stale jobs, and process queued jobs until stopped."""
        log.info("Worker %s starting (tasks=%s)", self.worker_id, self.tasks.names())
        await self._record_heartbeat()
        reclaimed = await self.queue.reclaim_stale_jobs(self.stale_job_seconds)
        if reclaimed:
            log.info("Reclaimed %d stale running job(s)", reclaimed)

        heartbeat_task = asyncio.create_task(
            self._heartbeat_loop(), name=f"worker-heartbeat:{self.worker_id}"
        )
        try:
            while not self._stop_event.is_set():
                await self._enqueue_due_watches()
                job = await self.queue.claim_next(self.worker_id)
                if job is None:
                    try:
                        await asyncio.wait_for(self._stop_event.wait(), timeout=self.poll_interval)
                    except TimeoutError:
                        continue
                    break
                task = asyncio.create_task(
                    self._execute_job(job), name=f"worker-job:{job.id}"
                )
                self._active_task = task
                try:
                    await asyncio.shield(task)
                except asyncio.CancelledError:
                    if self._stop_event.is_set():
                        break
                    raise
                finally:
                    if task.done():
                        self._active_task = None
        finally:
            if self._active_task is not None and not self._active_task.done():
                log.info(
                    "Draining active job %s (timeout=%.1fs)",
                    self._active_task.get_name(),
                    self.drain_timeout,
                )
                try:
                    await asyncio.wait_for(
                        asyncio.shield(self._active_task), timeout=self.drain_timeout
                    )
                except TimeoutError:
                    log.warning("Drain timeout reached; cancelling %s", self._active_task.get_name())
                    self._active_task.cancel()
                    await asyncio.gather(self._active_task, return_exceptions=True)
                self._active_task = None
            self._stop_event.set()
            heartbeat_task.cancel()
            await asyncio.gather(heartbeat_task, return_exceptions=True)
            log.info("Worker %s stopped cleanly", self.worker_id)

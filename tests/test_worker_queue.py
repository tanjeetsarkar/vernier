"""Unit tests for the durable SQLite job queue, worker runner, and `omni-bi worker` CLI."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path

from typer.testing import CliRunner

from omni_bi.cli import app
from omni_bi.worker import SQLiteJobQueue, TaskRegistry, WorkerRunner, build_default_tasks
from omni_bi.worker.queue import Job


class _FakeClock:
    def __init__(self, start: datetime) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now = self.now + timedelta(seconds=seconds)


class _FakeHeartbeatStore:
    def __init__(self) -> None:
        self.timestamps: list[datetime] = []

    async def set_worker_heartbeat(self, timestamp: datetime) -> None:
        self.timestamps.append(timestamp)


async def test_enqueue_deduplicates_by_idempotency_key() -> None:
    queue = SQLiteJobQueue(":memory:")
    first = await queue.enqueue("noop", {"a": 1}, idempotency_key="src:hash:1")
    second = await queue.enqueue("noop", {"a": 2}, idempotency_key="src:hash:1")
    assert second.id == first.id
    assert second.payload == {"a": 1}
    assert await queue.count() == 1
    await queue.close()


async def test_claim_next_is_exclusive_across_concurrent_workers(tmp_path: Path) -> None:
    queue = SQLiteJobQueue(tmp_path / "jobs.db")
    enqueued = await queue.enqueue("noop", {"x": 1}, idempotency_key="k1")
    claims = await asyncio.gather(
        queue.claim_next("worker-1"),
        queue.claim_next("worker-2"),
        queue.claim_next("worker-3"),
    )
    winners = [c for c in claims if c is not None]
    assert len(winners) == 1
    assert winners[0].id == enqueued.id
    assert winners[0].attempts == 1
    assert winners[0].status == "running"
    await queue.close()


async def test_retry_exponential_backoff_and_terminal_failure() -> None:
    clock = _FakeClock(datetime(2026, 12, 24, 0, 0, 0, tzinfo=UTC))
    queue = SQLiteJobQueue(":memory:", clock=clock)
    job = await queue.enqueue("flaky", {}, idempotency_key="retry-1", max_retries=3)

    expected_delays = [2, 4, 8]
    for idx, delay in enumerate(expected_delays, start=1):
        claimed = await queue.claim_next("w1")
        assert claimed is not None and claimed.id == job.id and claimed.attempts == idx
        failed = await queue.fail_with_retry(job.id, f"boom {idx}")
        assert failed.status == "queued"
        assert failed.run_after == clock.now + timedelta(seconds=delay)
        assert await queue.claim_next("w1") is None
        clock.advance(delay - 0.5)
        assert await queue.claim_next("w1") is None
        clock.advance(0.5)

    final_claim = await queue.claim_next("w1")
    assert final_claim is not None and final_claim.attempts == 4
    terminal = await queue.fail_with_retry(job.id, "Bearer sk-super-secret-token-value")
    assert terminal.status == "failed"
    assert terminal.error is not None and "sk-super-secret-token-value" not in terminal.error
    assert await queue.claim_next("w1") is None
    await queue.close()


async def test_non_retryable_failure_skips_retries() -> None:
    queue = SQLiteJobQueue(":memory:")
    job = await queue.enqueue("unknown", {}, idempotency_key="no-retry", max_retries=3)
    claimed = await queue.claim_next("w1")
    assert claimed is not None
    failed = await queue.fail_with_retry(job.id, "unknown task_type", retryable=False)
    assert failed.status == "failed"
    assert await queue.count("queued") == 0
    await queue.close()


async def test_reclaim_stale_jobs_respects_max_retries() -> None:
    clock = _FakeClock(datetime(2026, 12, 24, 0, 0, 0, tzinfo=UTC))
    queue = SQLiteJobQueue(":memory:", clock=clock)
    retryable = await queue.enqueue("noop", {}, idempotency_key="stale-retry", max_retries=2)
    claimed = await queue.claim_next("dead-worker")
    assert claimed is not None and claimed.id == retryable.id

    exhausted = await queue.enqueue("noop", {}, idempotency_key="stale-dead", max_retries=0)
    claimed2 = await queue.claim_next("dead-worker")
    assert claimed2 is not None and claimed2.id == exhausted.id

    clock.advance(600)
    reclaimed = await queue.reclaim_stale_jobs(stale_after_seconds=300)
    assert reclaimed == 2
    r1 = await queue.get(retryable.id)
    r2 = await queue.get(exhausted.id)
    assert r1 is not None and r1.status == "queued"
    assert r2 is not None and r2.status == "failed"
    await queue.close()


async def test_worker_runner_executes_heartbeats_and_drains_gracefully() -> None:
    queue = SQLiteJobQueue(":memory:")
    heartbeats = _FakeHeartbeatStore()
    tasks = build_default_tasks()

    started = asyncio.Event()
    release = asyncio.Event()
    executed: list[str] = []

    async def slow_task(job: Job) -> dict[str, object]:
        executed.append(job.idempotency_key)
        started.set()
        await release.wait()
        return {"done": True}

    tasks.register("slow", slow_task)
    first = await queue.enqueue("slow", {}, idempotency_key="job-1")
    second = await queue.enqueue("noop", {"ok": 1}, idempotency_key="job-2")

    runner = WorkerRunner(
        queue=queue,
        store=heartbeats,
        tasks=tasks,
        worker_id="test-worker",
        poll_interval=0.05,
        heartbeat_interval=0.05,
        drain_timeout=2.0,
    )
    loop_task = asyncio.create_task(runner.run())
    await asyncio.wait_for(started.wait(), timeout=2.0)

    runner.request_stop()
    release.set()
    await asyncio.wait_for(loop_task, timeout=2.0)

    assert heartbeats.timestamps
    assert executed == ["job-1"]
    j1 = await queue.get(first.id)
    j2 = await queue.get(second.id)
    assert j1 is not None and j1.status == "completed" and j1.result == {"done": True}
    assert j2 is not None and j2.status == "queued"
    await queue.close()


async def test_worker_runner_marks_unknown_task_failed() -> None:
    queue = SQLiteJobQueue(":memory:")
    heartbeats = _FakeHeartbeatStore()
    job = await queue.enqueue("does_not_exist", {}, idempotency_key="bad-task")
    runner = WorkerRunner(
        queue=queue,
        store=heartbeats,
        tasks=TaskRegistry(),
        poll_interval=0.05,
        heartbeat_interval=10.0,
    )
    loop_task = asyncio.create_task(runner.run())
    for _ in range(40):
        current = await queue.get(job.id)
        if current is not None and current.status == "failed":
            break
        await asyncio.sleep(0.02)
    runner.request_stop()
    await asyncio.wait_for(loop_task, timeout=2.0)
    final = await queue.get(job.id)
    assert final is not None and final.status == "failed"
    assert final.error is not None and "unknown task_type" in final.error
    await queue.close()


def test_worker_cli_help_exits_zero() -> None:
    result = CliRunner().invoke(app, ["worker", "--help"])
    assert result.exit_code == 0
    assert "background job worker" in result.stdout

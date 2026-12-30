"""Phase 5 integration tests for `/v1/batches` routes and Core worker `batch_consumer`."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from omni_bi.api.app import create_app
from omni_bi.config import Settings
from omni_bi.models import Run, new_id
from omni_bi.services import Services
from omni_bi.store.sqlite_store import SQLiteStore
from omni_bi.worker.batch_consumer import process_core_batch_entry, reap_core_batch_once
from vernier_contracts.batches import BatchSubJobMessage
from vernier_contracts.jobs import BatchJob, SubJob
from vernier_contracts.streams import STREAM_CORE_WORKER, STREAM_DLQ

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


class _FakeStreamBus:
    def __init__(self, inner: Any) -> None:
        self._inner = inner
        self.enqueued: list[tuple[str, dict[str, Any]]] = []

    async def publish(self, run_id: str, event_type: Any, payload: Any) -> Any:
        return await self._inner.publish(run_id, event_type, payload)

    def subscribe(self, run_id: str) -> Any:
        return self._inner.subscribe(run_id)

    async def enqueue_stream(self, stream: str, fields: dict[str, Any]) -> str:
        self.enqueued.append((stream, dict(fields)))
        return f"{len(self.enqueued)}-0"


class _FakeCoreRedis:
    def __init__(self, pending_map: dict[str, int] | None = None) -> None:
        self.pending_map = pending_map or {}
        self.dlq: list[dict[str, Any]] = []
        self.requeued: list[dict[str, Any]] = []
        self.acked: list[str] = []
        self.claimable: list[tuple[bytes, dict[bytes, bytes]]] = []

    async def xpending_range(
        self, _stream: str, _group: str, min: str, max: str, count: int
    ) -> list[dict[str, int]]:
        del max, count
        return [{"times_delivered": self.pending_map.get(min, 1)}]

    async def xadd(self, stream: str, fields: dict[str, Any], **_kw: Any) -> str:
        if stream == STREAM_DLQ:
            self.dlq.append(dict(fields))
        elif stream == STREAM_CORE_WORKER:
            self.requeued.append(dict(fields))
        return f"{len(self.dlq) + len(self.requeued)}-0"

    async def xack(self, _stream: str, _group: str, eid: str) -> int:
        self.acked.append(eid)
        return 1

    async def xautoclaim(self, *_args: Any, **_kw: Any) -> Any:
        batch = list(self.claimable)
        self.claimable.clear()
        return ("0-0", batch, [])


async def test_batches_routes_fail_closed_and_cancel_active_runs(
    settings: Settings, services: Services
) -> None:
    app = create_app(settings=settings, services=services)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client,
    ):
        # 503 when bus_backend is memory (no Redis Streams enqueue)
        r_503 = await client.post(
            "/v1/batches",
            json={
                "job_type": "bulk_ingest",
                "idempotency_key": "k-mem",
                "items": [{"ingestor": "local_dataset", "params": {"path": "x.csv"}}],
            },
        )
        assert r_503.status_code == 503

        # 501 for unimplemented bulk_transform
        r_501 = await client.post(
            "/v1/batches",
            json={
                "job_type": "bulk_transform",
                "idempotency_key": "k-xf",
                "items": [{"transform": "noop", "seed": {}}],
            },
        )
        assert r_501.status_code == 501

        # Enable fake Redis Streams enqueue on bus
        fake_bus = _FakeStreamBus(app.state.runs.bus)
        services.bus = fake_bus  # type: ignore[assignment]
        app.state.runs.bus = fake_bus

        r_ok = await client.post(
            "/v1/batches",
            json={
                "job_type": "bulk_ingest",
                "idempotency_key": "k-1",
                "max_in_flight": 2,
                "items": [
                    {"ingestor": "local_dataset", "params": {"path": "a.csv"}},
                    {"ingestor": "local_dataset", "params": {"path": "b.csv"}},
                ],
            },
        )
        assert r_ok.status_code == 201
        batch_id = r_ok.json()["batch"]["batch_id"]
        assert len(fake_bus.enqueued) == 2
        assert all(s == STREAM_CORE_WORKER for s, _ in fake_bus.enqueued)

        # Duplicate idempotency key does not re-enqueue
        r_dup = await client.post(
            "/v1/batches",
            json={
                "job_type": "bulk_ingest",
                "idempotency_key": "k-1",
                "items": [{"ingestor": "local_dataset", "params": {"path": "a.csv"}}],
            },
        )
        assert r_dup.status_code == 201
        assert r_dup.json()["batch"]["batch_id"] == batch_id
        assert len(fake_bus.enqueued) == 2

        # Link a running Run to item 0 and cancel batch -> cancels run and returns 409 on repeat
        detail = (await client.get(f"/v1/batches/{batch_id}")).json()
        item0_id = detail["items"][0]["item_id"]
        now = datetime.now(UTC)
        thr = await services.store.create_thread("batch")
        run = Run(
            id=new_id("run"),
            thread_id=thr.id,
            prompt="sweep",
            status="running",
            created_at=now,
            updated_at=now,
        )
        await services.store.create_run(run)
        await services.store.claim_batch_item(item0_id)
        await services.store.complete_batch_item(item0_id, run_id=run.id)
        # Re-create a separate running batch item to test active-run cancellation.
        r_b2 = await client.post(
            "/v1/batches",
            json={
                "job_type": "bulk_ingest",
                "idempotency_key": "k-2",
                "items": [{"ingestor": "local_dataset", "params": {"path": "c.csv"}}],
            },
        )
        b2_id = r_b2.json()["batch"]["batch_id"]
        b2_item_id = r_b2.json()["items"][0]["item_id"]
        # Attach run_id directly in SQLite via claim + update helper.
        await services.store.claim_batch_item(b2_item_id)
        assert isinstance(services.store, SQLiteStore)
        await services.store._call_tx(
            lambda conn: conn.execute(
                "UPDATE batch_job_items SET run_id=? WHERE item_id=?", (run.id, b2_item_id)
            )
        )
        r_cancel = await client.post(f"/v1/batches/{b2_id}/cancel")
        assert r_cancel.status_code == 200
        assert r_cancel.json()["status"] == "cancelled"
        cancelled_run = await services.store.get_run(run.id)
        assert cancelled_run is not None and cancelled_run.status == "cancelled"

        r_cancel_again = await client.post(f"/v1/batches/{b2_id}/cancel")
        assert r_cancel_again.status_code == 409


async def test_core_batch_consumer_ingest_retry_defer_and_reclaim(services: Services) -> None:
    now = datetime.now(UTC)
    csv_path = FIXTURES / "sample_sales.csv"
    job = BatchJob(
        batch_id="bat_core_1",
        project_id="prj_default",
        created_by="alice",
        job_type="bulk_ingest",
        status="queued",
        total_items=3,
        max_in_flight=1,
        idempotency_key="core-idem-1",
        created_at=now,
        updated_at=now,
    )
    items = [
        SubJob(
            item_id="bit_ok",
            batch_id=job.batch_id,
            item_index=0,
            payload_json={"ingestor": "local_dataset", "params": {"path": str(csv_path)}},
            max_retries=2,
            updated_at=now,
        ),
        SubJob(
            item_id="bit_bad",
            batch_id=job.batch_id,
            item_index=1,
            payload_json={"ingestor": "", "params": {}},
            max_retries=2,
            updated_at=now,
        ),
        SubJob(
            item_id="bit_xf",
            batch_id=job.batch_id,
            item_index=2,
            payload_json={"transform": "noop"},
            max_retries=2,
            updated_at=now,
        ),
    ]
    await services.store.create_batch_job(job, items)

    redis = _FakeCoreRedis()
    ok_msg = BatchSubJobMessage(
        batch_id=job.batch_id,
        item_id="bit_ok",
        item_index=0,
        project_id="prj_default",
        user_id="alice",
        job_type="bulk_ingest",
        payload_json=items[0].payload_json,
    )
    bad_msg = BatchSubJobMessage(
        batch_id=job.batch_id,
        item_id="bit_bad",
        item_index=1,
        project_id="prj_default",
        user_id="alice",
        job_type="bulk_ingest",
        payload_json=items[1].payload_json,
    )
    xf_msg = BatchSubJobMessage(
        batch_id=job.batch_id,
        item_id="bit_xf",
        item_index=2,
        project_id="prj_default",
        user_id="alice",
        job_type="bulk_transform",
        payload_json=items[2].payload_json,
    )

    assert (
        await process_core_batch_entry(
            services=services,
            redis_client=redis,
            entry_id="1-0",
            fields={"subjob": ok_msg.model_dump_json()},
        )
        == "completed"
    )
    assert (
        await process_core_batch_entry(
            services=services,
            redis_client=redis,
            entry_id="2-0",
            fields={"subjob": bad_msg.model_dump_json()},
        )
        == "dlq"
    )

    # Queue a reclaimable bulk_transform entry via XAUTOCLAIM -> quarantined non-retryably (no fake ok).
    redis.claimable.append((b"3-0", {b"subjob": xf_msg.model_dump_json().encode("utf-8")}))
    reclaimed = await reap_core_batch_once(
        services=services, redis_client=redis, consumer_name="wrk-1", min_idle_ms=0
    )
    assert reclaimed == ["dlq"]
    assert len(redis.dlq) == 2

    final = await services.store.get_batch_job(job.batch_id, "prj_default")
    assert final is not None
    assert final.status == "partial_failed"
    assert final.completed_items == 1
    assert final.failed_items == 2

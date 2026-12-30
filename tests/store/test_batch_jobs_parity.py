"""Phase 5 tests: `batch_jobs` & `batch_job_items` persistence, idempotency, concurrency, rollups."""

from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path

import pytest

from omni_bi.store.sqlite_store import SQLiteStore
from vernier_contracts.jobs import BatchJob, SubJob


def _make_batch(batch_id: str, idem: str, count: int, *, max_in_flight: int = 2) -> tuple[BatchJob, list[SubJob]]:
    now = datetime.now(UTC)
    job = BatchJob(
        batch_id=batch_id,
        project_id="prj_default",
        created_by="alice",
        job_type="bulk_research",
        status="queued",
        total_items=count,
        max_in_flight=max_in_flight,
        idempotency_key=idem,
        created_at=now,
        updated_at=now,
    )
    items = [
        SubJob(
            item_id=f"{batch_id}_item_{i}",
            batch_id=batch_id,
            item_index=i,
            payload_json={"prompt": f"Analyze item {i}"},
            max_retries=2,
            updated_at=now,
        )
        for i in range(count)
    ]
    return job, items


async def test_sqlite_batch_lifecycle_idempotency_and_partial_failed(tmp_path: Path) -> None:
    store = SQLiteStore(tmp_path / "batch.db", embedding_dim=64)
    try:
        job, items = _make_batch("bat_1", "idem-1", 4, max_in_flight=2)
        saved, saved_items, created = await store.create_batch_job(job, items)
        assert created is True and saved.total_items == 4 and len(saved_items) == 4

        # Duplicate idempotency key returns original without duplicating items
        job_dup, items_dup = _make_batch("bat_2", "idem-1", 4)
        same, same_items, created2 = await store.create_batch_job(job_dup, items_dup)
        assert created2 is False and same.batch_id == "bat_1" and len(same_items) == 4

        # Enforce max_in_flight=2
        c0, d0 = await store.claim_batch_item("bat_1_item_0")
        c1, d1 = await store.claim_batch_item("bat_1_item_1")
        c2, d2 = await store.claim_batch_item("bat_1_item_2")
        assert c0 is not None and not d0
        assert c1 is not None and not d1
        assert c2 is None and d2 is True

        # Item 0 completes; Item 1 fails twice -> DLQ; Item 2 completes; Item 3 completes
        await store.complete_batch_item("bat_1_item_0", run_id="run_0", result_json={"ok": True})
        u1, _ = await store.fail_batch_item("bat_1_item_1", error="transient", retryable=True)
        assert u1 is not None and u1.status == "queued" and u1.attempts == 1
        c1b, _ = await store.claim_batch_item("bat_1_item_1")
        assert c1b is not None and c1b.attempts == 2
        u1b, _ = await store.fail_batch_item("bat_1_item_1", error="fatal", retryable=True)
        assert u1b is not None and u1b.status == "dlq"

        await store.claim_batch_item("bat_1_item_2")
        await store.complete_batch_item("bat_1_item_2", result_json={"ok": True})
        await store.claim_batch_item("bat_1_item_3")
        final = await store.complete_batch_item("bat_1_item_3", result_json={"ok": True})
        assert final is not None
        assert final.status == "partial_failed"
        assert final.completed_items == 3
        assert final.failed_items == 1

        counts = await store.get_batch_counts("bat_1")
        assert (counts.completed, counts.dlq, counts.queued, counts.running) == (3, 1, 0, 0)

        # Cancelling a terminal batch must never regress its status to `cancelled`.
        after_cancel = await store.cancel_batch_job("bat_1", "prj_default")
        assert after_cancel is not None and after_cancel.status == "partial_failed"
    finally:
        await store.close()


async def test_postgres_batch_parity() -> None:
    pg_url = os.environ.get("OMNI_TEST_POSTGRES_URL")
    if not pg_url:
        pytest.skip("OMNI_TEST_POSTGRES_URL required")
    from omni_bi.store.postgres_store import PostgresStore

    store = await PostgresStore.create(pg_url, embedding_dim=64)
    try:
        key = f"pg-idem-{int(datetime.now(UTC).timestamp() * 1000)}"
        job, items = _make_batch(f"bat_{key[-8:]}", key, 2, max_in_flight=1)
        saved, _saved_items, created = await store.create_batch_job(job, items)
        assert created is True
        c0, d0 = await store.claim_batch_item(items[0].item_id)
        c1, d1 = await store.claim_batch_item(items[1].item_id)
        assert c0 is not None and not d0 and c1 is None and d1 is True
        await store.complete_batch_item(items[0].item_id, result_json={"ok": True})
        await store.claim_batch_item(items[1].item_id)
        done = await store.complete_batch_item(items[1].item_id, result_json={"ok": True})
        assert done is not None and done.status == "completed" and done.batch_id == saved.batch_id
        after_cancel = await store.cancel_batch_job(saved.batch_id, "prj_default")
        assert after_cancel is not None and after_cancel.status == "completed"
    finally:
        await store.close()

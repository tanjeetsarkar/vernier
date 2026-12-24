"""Unit & integration tests for the Milestone 2 Medallion pipeline, quality gate, DLQ, and ingestors."""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest

from omni_bi.models import Dataset, SemanticEntry, new_id, utcnow
from omni_bi.net.acquisition import Acquired, AcquisitionError
from omni_bi.net.egress import FetchResult
from omni_bi.pipeline import (
    MAX_DLQ_ROWS_PER_RUN,
    DlqRecord,
    PipelineRun,
    PipelineStage,
    QualityCheckResult,
    SyncSchedule,
    promote_to_silver,
    replay_dlq_record,
    validate_dataframe,
)
from omni_bi.plugins.ingestors.rss_news import RssNewsIngestor, RssNewsInput
from omni_bi.plugins.ingestors.web_url import DomainCircuitBreaker, WebUrlIngestor, WebUrlInput
from omni_bi.project_models import DEFAULT_PROJECT_ID
from omni_bi.services import Services
from omni_bi.store.blob_store import LocalBlobStore
from omni_bi.store.sqlite_store import SQLiteStore


def test_pipeline_pydantic_models_contract() -> None:
    now = utcnow()
    schedule = SyncSchedule(
        schedule_id="sch_1",
        project_id=DEFAULT_PROJECT_ID,
        source_id="src_1",
        ingestor_name="dlt_connector",
        cron_expr="0 */6 * * *",
        config_encrypted="{}",
    )
    assert schedule.cursor_state_json == "{}" and schedule.enabled is True

    check = QualityCheckResult(
        check_name="non_empty", passed=True, severity="info", affected_rows=3, details="ok"
    )
    run = PipelineRun(
        run_id="prn_1",
        project_id=DEFAULT_PROJECT_ID,
        source_id="src_1",
        idempotency_key="src_1:abc:v1",
        quality_checks=[check],
        started_at=now,
    )
    assert run.stage == PipelineStage.QUEUED

    dlq = DlqRecord(
        dlq_id="dlq_1",
        pipeline_run_id="prn_1",
        source_id="src_1",
        row_index=2,
        raw_payload_json='{"amount":"bad"}',
        error_code="TYPE_COERCION",
        error_detail="not numeric",
        created_at=now,
    )
    assert dlq.replayed is False


def test_validate_dataframe_normalizes_and_quarantines_bad_rows() -> None:
    df = pd.DataFrame(
        {
            "Order Date": ["2026-01-01", "2026-01-02", "2026-01-03"],
            "Total Amount": ["100.5", "not-a-number", "250.0"],
            "ItemCount": ["2", "3", "bad-int"],
        }
    )
    clean_df, report = validate_dataframe(
        df,
        pipeline_run_id="prn_test",
        source_id="src_orders",
        expected_schema={"Order Date": "datetime", "Total Amount": "float", "ItemCount": "int"},
    )
    assert list(clean_df.columns) == ["order_date", "total_amount", "item_count"]
    assert report.normalized_columns == {
        "Order Date": "order_date",
        "Total Amount": "total_amount",
        "ItemCount": "item_count",
    }
    assert report.valid_rows == 1
    assert report.quarantined_rows == 2
    assert len(report.dlq_records) == 2
    assert {r.row_index for r in report.dlq_records} == {1, 2}
    assert all(r.error_code == "TYPE_COERCION" for r in report.dlq_records)
    rename_check = next(c for c in report.checks if c.check_name == "snake_case_columns")
    assert rename_check.severity == "warning"


def test_validate_dataframe_caps_dlq_records_at_10000() -> None:
    rows = 10_050
    df = pd.DataFrame({"amount": ["bad"] * rows})
    clean_df, report = validate_dataframe(
        df,
        pipeline_run_id="prn_cap",
        source_id="src_cap",
        expected_schema={"amount": "float"},
    )
    assert len(clean_df) == 0
    assert report.quarantined_rows == rows
    assert len(report.dlq_records) == MAX_DLQ_ROWS_PER_RUN


def test_validate_dataframe_empty_null_spike_and_schema_drift() -> None:
    empty_df, empty_report = validate_dataframe(
        pd.DataFrame(), pipeline_run_id="prn_empty", source_id="src_empty"
    )
    assert len(empty_df) == 0 and empty_report.has_errors is True
    assert any(c.check_name == "non_empty" and not c.passed for c in empty_report.checks)

    sem = SemanticEntry(
        id=new_id("sem"),
        project_id=DEFAULT_PROJECT_ID,
        kind="metric",
        name="gross_revenue",
        description="Total revenue",
        dataset_name="sales",
        sql_expression="SUM(revenue)",
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    drifted_df = pd.DataFrame({"region": ["West", "East", "North"], "notes": [None, None, "ok"]})
    _, drift_report = validate_dataframe(
        drifted_df,
        pipeline_run_id="prn_drift",
        source_id="src_sales",
        prior_schema={"region": "str", "revenue": "float", "notes": "str"},
        prior_null_rates={"region": 0.0, "notes": 0.0},
        semantic_entries=[sem],
    )
    drift_check = next(c for c in drift_report.checks if c.check_name == "schema_drift")
    assert not drift_check.passed and drift_check.severity == "error"
    null_check = next(c for c in drift_report.checks if c.check_name == "null_rate_spike")
    assert not null_check.passed and null_check.severity == "warning"


async def test_promote_to_silver_ready_degraded_failed_and_dlq_replay(
    tmp_path: Path, store: SQLiteStore
) -> None:
    blobs = LocalBlobStore(tmp_path / "blobs")
    silver_dir = tmp_path / "silver"
    ds_id = new_id("ds")

    # 1. Valid dataset -> Bronze blob + immutable Silver Parquet + READY.
    clean_csv = tmp_path / "clean.csv"
    clean_csv.write_text("Order ID,Amount\n1,10.5\n2,20.0\n", encoding="utf-8")
    res_ready = await promote_to_silver(
        source_path=clean_csv,
        fmt="csv",
        dataset_id=ds_id,
        source_id=ds_id,
        project_id=DEFAULT_PROJECT_ID,
        blobs=blobs,
        silver_dir=silver_dir,
        store=store,
    )
    assert res_ready.pipeline_run.stage == PipelineStage.READY
    assert blobs.exists(res_ready.bronze_hash)
    assert res_ready.silver_snapshot_path is not None
    assert res_ready.silver_snapshot_path.is_file()
    assert res_ready.silver_snapshot_path.parent == (silver_dir / ds_id).resolve()
    assert res_ready.row_count == 2
    assert [c.name for c in res_ready.columns] == ["order_id", "amount"]

    dataset = Dataset(
        id=ds_id,
        name="orders",
        source_plugin="local_dataset",
        source_uri="clean.csv",
        blob_hash=res_ready.bronze_hash,
        row_count=res_ready.row_count,
        columns=res_ready.columns,
        ingested_at=utcnow(),
        active_snapshot_path=str(res_ready.silver_snapshot_path),
    )
    await store.add_dataset(dataset, project_id=DEFAULT_PROJECT_ID)

    # 2. Mixed valid + malformed batch -> DEGRADED + row quarantined to dlq_records.
    mixed_csv = tmp_path / "mixed.csv"
    mixed_csv.write_text("order_id,amount\n3,30.0\n4,oops\n", encoding="utf-8")
    res_deg = await promote_to_silver(
        source_path=mixed_csv,
        fmt="csv",
        dataset_id=ds_id,
        source_id=ds_id,
        project_id=DEFAULT_PROJECT_ID,
        blobs=blobs,
        silver_dir=silver_dir,
        store=store,
        prior_columns=res_ready.columns,
    )
    assert res_deg.pipeline_run.stage == PipelineStage.DEGRADED
    assert res_deg.row_count == 1
    assert res_deg.pipeline_run.rows_quarantined == 1
    assert res_deg.silver_snapshot_path is not None
    dlq_rows = await store.list_dlq_records(source_id=ds_id)
    assert len(dlq_rows) == 1
    bad_record = dlq_rows[0]

    # Replaying a still-invalid DLQ record leaves it unreplayed.
    bad_replay = await replay_dlq_record(
        store, silver_dir=silver_dir, dlq_id=bad_record.dlq_id, project_id=DEFAULT_PROJECT_ID
    )
    assert bad_replay.replayed is False
    still_bad = await store.get_dlq_record(bad_record.dlq_id)
    assert still_bad is not None and still_bad.replayed is False

    # Seed a corrected quarantined record and replay -> new immutable Silver snapshot created.
    orig_snapshot_bytes = res_ready.silver_snapshot_path.read_bytes()
    fixed_dlq = DlqRecord(
        dlq_id=new_id("dlq"),
        pipeline_run_id=res_deg.pipeline_run.run_id,
        source_id=ds_id,
        row_index=1,
        raw_payload_json=json.dumps({"order_id": 4, "amount": 42.5}),
        error_code="TYPE_COERCION",
        error_detail="fixed manually",
        replayed=False,
        created_at=utcnow(),
    )
    await store.add_dlq_records([fixed_dlq])
    ok_replay = await replay_dlq_record(
        store, silver_dir=silver_dir, dlq_id=fixed_dlq.dlq_id, project_id=DEFAULT_PROJECT_ID
    )
    assert ok_replay.replayed is True
    assert ok_replay.silver_snapshot_path is not None
    assert Path(ok_replay.silver_snapshot_path) != res_ready.silver_snapshot_path
    assert res_ready.silver_snapshot_path.read_bytes() == orig_snapshot_bytes
    updated_ds = await store.get_dataset(ds_id, project_id=DEFAULT_PROJECT_ID)
    assert updated_ds is not None and updated_ds.row_count == 3
    assert updated_ds.active_snapshot_path == ok_replay.silver_snapshot_path
    marked = await store.get_dlq_record(fixed_dlq.dlq_id)
    assert marked is not None and marked.replayed is True

    # 3. Empty dataset -> FAILED, no snapshot written.
    empty_csv = tmp_path / "empty.csv"
    empty_csv.write_text("order_id,amount\n", encoding="utf-8")
    res_fail = await promote_to_silver(
        source_path=empty_csv,
        fmt="csv",
        dataset_id=ds_id,
        source_id=ds_id,
        project_id=DEFAULT_PROJECT_ID,
        blobs=blobs,
        silver_dir=silver_dir,
        store=store,
    )
    assert res_fail.pipeline_run.stage == PipelineStage.FAILED
    assert res_fail.silver_snapshot_path is None


async def test_rss_news_persists_etag_and_last_modified_cursor(services: Services) -> None:
    feed_url = "https://feeds.example.com/news.xml"
    xml = (
        b'<?xml version="1.0"?><rss version="2.0"><channel><title>T</title>'
        b"<item><title>Hello</title><link>https://feeds.example.com/1</link>"
        b"<description>World</description></item></channel></rss>"
    )
    captured_headers: list[dict[str, str] | None] = []

    class FakeAcq:
        async def acquire(
            self, url: str, *, kind: str = "page", extra_headers: dict[str, str] | None = None
        ) -> Acquired:
            captured_headers.append(extra_headers)
            import httpx

            snap = FetchResult(
                url=url,
                status_code=200,
                content_type="application/rss+xml",
                body=xml,
                headers=httpx.Headers(
                    {"etag": '"v42"', "last-modified": "Wed, 15 Jan 2025 13:00:00 GMT"}
                ),
            )
            return Acquired(snapshot=snap, method="feed")

    schedule = SyncSchedule(
        schedule_id="sch_rss",
        project_id=DEFAULT_PROJECT_ID,
        source_id="feed_news",
        ingestor_name="rss_news",
        cron_expr="0 * * * *",
        config_encrypted=json.dumps({"url": feed_url}),
    )
    await services.store.upsert_sync_schedule(schedule)

    ctx = services.context(project_id=DEFAULT_PROJECT_ID)
    ctx.acquisition = FakeAcq()  # type: ignore[assignment]
    ingestor = RssNewsIngestor()
    first = await ingestor.ingest(ctx, RssNewsInput(url=feed_url, source_id="feed_news"))
    assert len(first.documents) == 1
    assert first.documents[0].metadata["etag"] == '"v42"'

    updated = await services.store.get_sync_schedule("sch_rss")
    assert updated is not None
    cursor = json.loads(updated.cursor_state_json)
    assert cursor["etag"] == '"v42"'
    assert cursor["last_modified"] == "Wed, 15 Jan 2025 13:00:00 GMT"

    await ingestor.ingest(ctx, RssNewsInput(url=feed_url, source_id="feed_news"))
    assert captured_headers[0] is None
    assert captured_headers[1] == {
        "if-none-match": '"v42"',
        "if-modified-since": "Wed, 15 Jan 2025 13:00:00 GMT",
    }


async def test_web_url_circuit_breaker_backoff_and_no_block_bypass(services: Services) -> None:
    now = [0.0]
    sleeps: list[float] = []

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)
        now[0] += delay

    breaker = DomainCircuitBreaker(failure_threshold=2, cooldown_seconds=30.0, clock=lambda: now[0])
    ingestor = WebUrlIngestor(
        circuit_breaker=breaker, max_retries=2, base_backoff_seconds=0.5, sleep=fake_sleep
    )

    calls = 0

    class FailingAcq:
        async def acquire(
            self, url: str, *, kind: str = "page", extra_headers: dict[str, str] | None = None
        ) -> Acquired:
            nonlocal calls
            calls += 1
            raise AcquisitionError("fetch failed with HTTP 503")

    ctx = services.context(project_id=DEFAULT_PROJECT_ID)
    ctx.acquisition = FailingAcq()  # type: ignore[assignment]
    with pytest.raises(AcquisitionError, match="HTTP 503"):
        await ingestor.ingest(ctx, WebUrlInput(url="https://flaky.example.com/a"))
    # Circuit opens after 2 failures (1 backoff sleep between attempt 0 and attempt 1).
    assert calls == 2 and sleeps == [0.5]

    with pytest.raises(AcquisitionError, match="circuit open"):
        await ingestor.ingest(ctx, WebUrlInput(url="https://flaky.example.com/b"))
    assert calls == 2  # Fast-failed without hitting network.

    # Publisher blocks must return immediately without retrying or opening the breaker.
    block_calls = 0

    class BlockedAcq:
        async def acquire(
            self, url: str, *, kind: str = "page", extra_headers: dict[str, str] | None = None
        ) -> Acquired:
            nonlocal block_calls
            block_calls += 1
            snap = FetchResult(url=url, status_code=403, content_type="text/html", body=b"")
            return Acquired(snapshot=snap, blocked="paywall", method="http")

    ctx.acquisition = BlockedAcq()  # type: ignore[assignment]
    res = await ingestor.ingest(ctx, WebUrlInput(url="https://walled.example.com/article"))
    assert block_calls == 1 and len(res.blocked_sources) == 1

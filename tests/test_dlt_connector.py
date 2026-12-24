"""Tests for `DltConnectorIngestor`, `/v1/pipelines/*` routes, and worker pipeline tasks."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from omni_bi.api.app import create_app
from omni_bi.config import Settings
from omni_bi.models import new_id, utcnow
from omni_bi.pipeline.models import DlqRecord, PipelineRun, PipelineStage, SyncSchedule
from omni_bi.plugins.ingestors.dlt_connector import DltConnectorIngestor, DltConnectorInput
from omni_bi.project_models import DEFAULT_PROJECT_ID
from omni_bi.services import Services
from omni_bi.worker.queue import SQLiteJobQueue
from omni_bi.worker.runner import WorkerRunner
from omni_bi.worker.tasks import build_pipeline_tasks


async def test_dlt_connector_rest_api_incremental_and_medallion(services: Services) -> None:
    assert "dlt_connector" in services.registry.ingestors

    requests_seen: list[dict[str, str]] = []
    pages = [
        [
            {"id": 1, "name": "Alpha", "updated_at": "2026-01-01T00:00:00Z", "score": 10.5},
            {"id": 2, "name": "Beta", "updated_at": "2026-01-02T00:00:00Z", "score": 20.0},
        ],
        [
            {"id": 3, "name": "Gamma", "updated_at": "2026-01-03T00:00:00Z", "score": 30.0},
        ],
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        requests_seen.append(dict(request.url.params))
        idx = 0 if "updated_at" not in request.url.params else 1
        return httpx.Response(200, json={"items": pages[idx]})

    schedule = SyncSchedule(
        schedule_id="sch_api",
        project_id=DEFAULT_PROJECT_ID,
        source_id="src_api_items",
        ingestor_name="dlt_connector",
        cron_expr="0 * * * *",
        config_encrypted="{}",
    )
    await services.store.upsert_sync_schedule(schedule)

    ingestor = DltConnectorIngestor(http_client=httpx.Client(transport=httpx.MockTransport(handler)))
    ctx = services.context(project_id=DEFAULT_PROJECT_ID)
    params = DltConnectorInput(
        source_type="rest_api",
        source_config={
            "url": "https://api.example.com/items",
            "data_path": "items",
            "cursor_field": "updated_at",
        },
        dataset_name="api_items",
        source_id="src_api_items",
    )

    first = await ingestor.ingest(ctx, params)
    assert len(first.datasets) == 1
    ds = first.datasets[0]
    assert ds.active_snapshot_path is not None
    assert await asyncio.to_thread(Path(ds.active_snapshot_path).is_file)
    assert ds.row_count == 2
    assert requests_seen[0] == {}

    sql_res = await ctx.analytics.execute_readonly_sql("SELECT COUNT(*) FROM api_items")
    assert sql_res.rows == [[2]]

    saved_sch = await services.store.get_sync_schedule("sch_api")
    assert saved_sch is not None
    assert json.loads(saved_sch.cursor_state_json)["updated_at"] == "2026-01-02T00:00:00Z"

    # Second run forwards persisted incremental cursor state.
    second = await ingestor.ingest(ctx, params)
    assert len(second.datasets) == 1
    assert requests_seen[1]["updated_at"] == "2026-01-02T00:00:00Z"
    assert second.datasets[0].row_count == 1
    saved_sch2 = await services.store.get_sync_schedule("sch_api")
    assert saved_sch2 is not None
    assert json.loads(saved_sch2.cursor_state_json)["updated_at"] == "2026-01-03T00:00:00Z"


async def test_pipeline_routes_and_worker_end_to_end(
    settings: Settings, services: Services, tmp_path: Path
) -> None:
    sample_csv = tmp_path / "orders.csv"
    sample_csv.write_text("order_id,amount\n1,12.5\n2,25.0\n", encoding="utf-8")

    schedule = SyncSchedule(
        schedule_id="sch_local",
        project_id=DEFAULT_PROJECT_ID,
        source_id="src_orders",
        ingestor_name="local_dataset",
        cron_expr="0 0 * * *",
        config_encrypted=json.dumps({"path": str(sample_csv)}),
    )
    await services.store.upsert_sync_schedule(schedule)

    app = create_app(settings, services=services)
    with TestClient(app) as client:
        # Unknown source -> 404.
        assert client.post("/v1/pipelines/missing_src/sync").status_code == 404

        # Raw filesystem path over HTTP -> 400.
        bad_http = client.post(
            "/v1/pipelines/http_fs/sync",
            json={
                "ingestor_name": "dlt_connector",
                "params": {
                    "source_type": "filesystem",
                    "source_config": {"path": str(sample_csv)},
                    "dataset_name": "bad",
                },
            },
        )
        assert bad_http.status_code == 400

        # Valid sync trigger -> 202 and idempotent replay on duplicate key.
        resp1 = client.post(
            "/v1/pipelines/src_orders/sync",
            json={"idempotency_key": "src_orders:run1"},
        )
        assert resp1.status_code == 202
        body1 = resp1.json()
        assert body1["status"] == "queued" and body1["idempotent_replay"] is False

        resp2 = client.post(
            "/v1/pipelines/src_orders/sync",
            json={"idempotency_key": "src_orders:run1"},
        )
        assert resp2.status_code == 202
        body2 = resp2.json()
        assert body2["pipeline_run_id"] == body1["pipeline_run_id"]
        assert body2["job_id"] == body1["job_id"]
        assert body2["idempotent_replay"] is True

        runs_resp = client.get("/v1/pipelines/runs", params={"source_id": "src_orders"})
        assert runs_resp.status_code == 200
        assert len(runs_resp.json()) == 1

    # Run the durable worker handler directly against the queued job.
    async def _svc_factory() -> Services:
        return services

    tasks = build_pipeline_tasks(settings, services_factory=_svc_factory)
    queue = SQLiteJobQueue(settings.sqlite_path)
    try:
        job = await queue.claim_next("test-worker")
        assert job is not None and job.task_type == "pipeline_sync"
        handler = tasks.get(job.task_type)
        assert handler is not None
        result = await handler(job)
        await queue.complete(job.id, result)
        assert result is not None and result["stage"] == "ready"
    finally:
        await queue.close()

    with TestClient(app) as client:
        done_run = client.get(f"/v1/pipelines/runs/{body1['pipeline_run_id']}")
        assert done_run.status_code == 200
        assert done_run.json()["stage"] == "ready"
        assert done_run.json()["rows_ingested"] == 2

        # Seed a valid DLQ record for replay testing.
        ds = await services.store.get_dataset_by_name("orders")
        assert ds is not None
        dlq_id = new_id("dlq")
        await services.store.add_dlq_records(
            [
                DlqRecord(
                    dlq_id=dlq_id,
                    pipeline_run_id=body1["pipeline_run_id"],
                    source_id=ds.id,
                    row_index=2,
                    raw_payload_json=json.dumps({"order_id": 3, "amount": 99.0}),
                    error_code="TYPE_COERCION",
                    error_detail="recovered",
                    replayed=False,
                    created_at=utcnow(),
                )
            ]
        )

        assert client.post("/v1/pipelines/dlq/dlq_missing/replay").status_code == 404
        dlq_list = client.get("/v1/pipelines/dlq", params={"replayed": False})
        assert dlq_list.status_code == 200
        assert any(r["dlq_id"] == dlq_id for r in dlq_list.json())

        replay_resp = client.post(f"/v1/pipelines/dlq/{dlq_id}/replay")
        assert replay_resp.status_code == 202
        assert replay_resp.json()["status"] == "queued"

    # Execute queued dlq_replay via WorkerRunner cleanly.
    queue2 = SQLiteJobQueue(settings.sqlite_path)
    runner = WorkerRunner(queue=queue2, store=services.store, tasks=tasks, poll_interval=0.05)
    try:
        replay_job = await queue2.claim_next("test-worker")
        assert replay_job is not None and replay_job.task_type == "dlq_replay"
        replay_handler = tasks.get("dlq_replay")
        assert replay_handler is not None
        replay_res = await replay_handler(replay_job)
        await queue2.complete(replay_job.id, replay_res)
        assert replay_res is not None and replay_res["replayed"] is True
    finally:
        await queue2.close()
        del runner

    with TestClient(app) as client:
        assert client.post(f"/v1/pipelines/dlq/{dlq_id}/replay").status_code == 409

    sql_after = await services.context(project_id=DEFAULT_PROJECT_ID).analytics.execute_readonly_sql(
        "SELECT COUNT(*) FROM orders"
    )
    assert sql_after.rows == [[3]]
    assert await services.store.get_pipeline_run(body1["pipeline_run_id"]) is not None
    assert isinstance(
        await services.store.get_pipeline_run(body1["pipeline_run_id"]), PipelineRun
    )
    run_obj = await services.store.get_pipeline_run(body1["pipeline_run_id"])
    assert run_obj is not None and run_obj.stage == PipelineStage.READY

"""Storage parity contract tests covering both `SQLiteStore` and `PostgresStore`."""

from __future__ import annotations

import asyncio
import hashlib
import os
from collections.abc import AsyncIterator
from datetime import timedelta
from pathlib import Path

import pytest
from alembic.config import Config

from alembic import command
from omni_bi.models import (
    ApprovalRequest,
    ColumnProfile,
    Dataset,
    Decision,
    Document,
    Run,
    SemanticEntry,
    WorkspaceSettings,
    new_id,
    utcnow,
)
from omni_bi.pipeline.models import DlqRecord, PipelineRun, PipelineStage, SyncSchedule
from omni_bi.plugins.packs import ResearchPack
from omni_bi.project_models import ProjectPatch
from omni_bi.reports.models import BlockKind, LivingReport, ReportBlock
from omni_bi.security.audit import AuditEvent
from omni_bi.store.base import Chunk, DuplicateNameError, EmbeddingDimMismatchError, MetadataStore
from omni_bi.store.sqlite_store import SQLiteStore
from omni_bi.telemetry_usage import UsageEvent
from omni_bi.watch_models import Watch
from tests.conftest import TEST_DIM

ROOT = Path(__file__).resolve().parents[2]


def _make_doc(title: str, body: str) -> Document:
    return Document(
        id=new_id("doc"),
        source_plugin="test",
        source_uri=f"https://news.test/{title}",
        title=title,
        content_md=body,
        content_hash=hashlib.sha256(body.encode()).hexdigest(),
        ingested_at=utcnow(),
    )


def _axis(i: int) -> list[float]:
    vec = [0.0] * TEST_DIM
    vec[i] = 1.0
    return vec


@pytest.fixture(params=["sqlite", "postgres"])
async def parity_store(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[MetadataStore]:
    if request.param == "sqlite":
        s = SQLiteStore(tmp_path / "parity.db", embedding_dim=TEST_DIM)
        yield s
        await s.close()
        return

    pg_url = os.environ.get("OMNI_TEST_POSTGRES_URL")
    if not pg_url:
        pytest.skip("OMNI_TEST_POSTGRES_URL not set")

    import asyncpg

    from omni_bi.store.postgres_base import normalize_asyncpg_dsn
    from omni_bi.store.postgres_store import PostgresStore

    dsn = normalize_asyncpg_dsn(pg_url)
    base_dsn, _db = dsn.rsplit("/", 1)
    test_db = "vernier_test_parity"
    admin = await asyncpg.connect(f"{base_dsn}/postgres")
    try:
        await admin.execute(f'DROP DATABASE IF EXISTS "{test_db}" WITH (FORCE)')
        await admin.execute(f'CREATE DATABASE "{test_db}"')
    finally:
        await admin.close()

    target_dsn = f"{base_dsn}/{test_db}"
    monkeypatch.setenv("OMNI_DATABASE_URL", target_dsn)
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "alembic"))
    await asyncio.to_thread(command.upgrade, cfg, "head")

    pg = await PostgresStore.create(target_dsn, embedding_dim=TEST_DIM)
    try:
        yield pg
    finally:
        await pg.close()
        admin = await asyncpg.connect(f"{base_dsn}/postgres")
        try:
            await admin.execute(f'DROP DATABASE IF EXISTS "{test_db}" WITH (FORCE)')
        finally:
            await admin.close()


async def test_duplicate_content_is_skipped(parity_store: MetadataStore) -> None:
    doc = _make_doc("a", "Acme strike hits deliveries")
    assert await parity_store.add_document(doc)
    dup = doc.model_copy(update={"id": new_id("doc")})
    assert not await parity_store.add_document(dup)
    assert await parity_store.count_documents() == 1


async def test_lexical_semantic_and_hybrid_search(parity_store: MetadataStore) -> None:
    strike = _make_doc("strike", "Dockworkers are striking at northeast ports")
    weather = _make_doc("weather", "Sunny skies over the west coast")
    car = _make_doc("cars", "Automobile sales rose")
    acme = _make_doc("acme", "Acme logistics backlog")
    await parity_store.add_document(strike)
    await parity_store.add_document(weather)
    await parity_store.add_document(
        car, [Chunk(chunk_id="c1", text=car.content_md, embedding=_axis(3))]
    )
    await parity_store.add_document(
        acme, [Chunk(chunk_id="c2", text=acme.content_md, embedding=_axis(1))]
    )

    lex = await parity_store.search_documents("port strikes")
    assert [h.title for h in lex] == ["strike"]
    assert lex[0].match == "lexical"

    sem = await parity_store.search_documents("vehicle", embedding=_axis(3))
    assert sem[0].doc_id == car.id and sem[0].match == "semantic"

    hyb = await parity_store.search_documents("acme backlog", embedding=_axis(1))
    assert hyb[0].match == "both"

    assert await parity_store.search_documents('NEAR( "x" OR) AND *') == []


async def test_events_gapless_monotonic_seq(parity_store: MetadataStore) -> None:
    thread = await parity_store.create_thread("t")
    run = Run(
        id=new_id("run"), thread_id=thread.id, prompt="p", created_at=utcnow(), updated_at=utcnow()
    )
    await parity_store.create_run(run)
    await asyncio.gather(
        *(parity_store.append_event(run.id, "step_started", {"i": i}) for i in range(20))
    )
    events = await parity_store.list_events(run.id)
    assert [e.seq for e in events] == list(range(1, 21))
    assert [e.seq for e in await parity_store.list_events(run.id, after_seq=17)] == [18, 19, 20]


async def test_approval_resolves_exactly_once(parity_store: MetadataStore) -> None:
    thread = await parity_store.create_thread("t")
    run = Run(
        id=new_id("run"), thread_id=thread.id, prompt="p", created_at=utcnow(), updated_at=utcnow()
    )
    await parity_store.create_run(run)
    apr = ApprovalRequest(
        id=new_id("apr"),
        run_id=run.id,
        action_plugin="export_report",
        action_args={"format": "md"},
        args_digest="0" * 64,
        reason="r",
        created_at=utcnow(),
    )
    await parity_store.create_approval(apr)
    results = await asyncio.gather(
        *(parity_store.resolve_approval(apr.id, "approved", "") for _ in range(5))
    )
    assert results.count(True) == 1

    # CAS claim_approval_execution must let exactly one concurrent caller run the action.
    claims = await asyncio.gather(
        *(parity_store.claim_approval_execution(apr.id) for _ in range(5))
    )
    assert claims.count(True) == 1


async def test_core_domain_mixins_roundtrip(parity_store: MetadataStore) -> None:
    assert await parity_store.ping()
    now = utcnow()
    await parity_store.set_worker_heartbeat(now)
    hb = await parity_store.get_worker_heartbeat()
    assert hb is not None

    # Projects & workspace settings
    prj = await parity_store.create_project("Phase 1 Test")
    patched = await parity_store.patch_project(prj.id, ProjectPatch(goal_summary="verify parity"))
    assert patched.goal_summary == "verify parity"
    await parity_store.set_workspace_settings(WorkspaceSettings(web_search_enabled=True))
    assert (await parity_store.get_workspace_settings()).web_search_enabled

    # Datasets & snapshots
    ds = Dataset(
        id=new_id("ds"),
        name="sales_p1",
        source_plugin="local_dataset",
        source_uri="file:///tmp/sales.csv",
        blob_hash="a" * 64,
        row_count=10,
        columns=[ColumnProfile(name="rev", dtype="DOUBLE", null_pct=0.0, distinct_count=10)],
        ingested_at=now,
        active_snapshot_path="s3://vernier/silver/ds_1/snp_1.parquet",
    )
    await parity_store.add_dataset(ds, project_id=prj.id)
    got_ds = await parity_store.get_dataset(ds.id, project_id=prj.id)
    assert got_ds is not None and got_ds.active_snapshot_path == ds.active_snapshot_path

    # Semantic layer uniqueness
    sem = SemanticEntry(
        id=new_id("sem"),
        project_id=prj.id,
        kind="metric",
        name="gross_revenue",
        description="Sum of sales",
        created_at=now,
        updated_at=now,
    )
    await parity_store.add_semantic_entry(sem)
    with pytest.raises(DuplicateNameError):
        await parity_store.add_semantic_entry(sem.model_copy(update={"id": new_id("sem")}))

    # Pipeline runs, schedules, DLQ
    prun = await parity_store.create_pipeline_run(
        PipelineRun(
            run_id=new_id("prn"),
            project_id=prj.id,
            source_id=ds.id,
            idempotency_key=f"idem-{new_id('k')}",
            stage=PipelineStage.READY,
            started_at=now,
        )
    )
    assert await parity_store.get_pipeline_run(prun.run_id) is not None
    sched = await parity_store.upsert_sync_schedule(
        SyncSchedule(
            schedule_id=new_id("sch"),
            project_id=prj.id,
            source_id=ds.id,
            ingestor_name="dlt_connector",
            cron_expr="0 * * * *",
            config_encrypted="enc",
        )
    )
    assert (await parity_store.get_sync_schedule(sched.schedule_id)) is not None
    dlq_id = new_id("dlq")
    await parity_store.add_dlq_records(
        [
            DlqRecord(
                dlq_id=dlq_id,
                pipeline_run_id=prun.run_id,
                source_id=ds.id,
                raw_payload_json='{"bad":1}',
                error_code="schema",
                error_detail="bad type",
                created_at=now,
            )
        ]
    )
    replayed = await parity_store.mark_dlq_replayed(dlq_id)
    assert replayed is not None and replayed.replayed

    # Watches
    w = await parity_store.create_watch(
        Watch(
            watch_id=new_id("wtc"),
            project_id=prj.id,
            name="daily check",
            cron_expr="0 9 * * *",
            next_run_at=now - timedelta(minutes=5),
            created_at=now,
            updated_at=now,
        )
    )
    assert any(x.watch_id == w.watch_id for x in await parity_store.list_due_watches(now))

    # Security & Governance
    await parity_store.set_project_membership(prj.id, "alice", "analyst", now)
    assert await parity_store.get_project_membership(prj.id, "alice") == "analyst"
    await parity_store.put_encrypted_secret("global", "API_KEY", "cipher", now)
    assert await parity_store.get_encrypted_secret("global", "API_KEY") == "cipher"
    user = await parity_store.create_local_user("Alice@Example.com", "hash", "analyst")
    assert user["email"] == "alice@example.com"
    assert await parity_store.set_project_monthly_budget(prj.id, 100_000)
    assert await parity_store.get_project_monthly_budget(prj.id) == 100_000
    await parity_store.append_audit_event(
        AuditEvent(
            event_id=new_id("aud"),
            timestamp=now,
            actor_id="alice",
            actor_role="analyst",
            action="config.updated",
            target_type="project",
            target_id=prj.id,
            project_id=prj.id,
        )
    )
    assert len(await parity_store.list_audit_events(project_id=prj.id)) == 1
    month = now.strftime("%Y-%m")
    await parity_store.append_usage_event(
        UsageEvent(
            id=new_id("usg"),
            timestamp=now,
            month=month,
            project_id=prj.id,
            user_id="alice",
            model="qwen2.5:3b",
            total_tokens=250,
            prompt_tokens=200,
            completion_tokens=50,
        )
    )
    assert await parity_store.sum_project_tokens_for_month(prj.id, month) == 250

    # Reports & packs & decisions & interrupted recovery
    report = LivingReport(
        report_id=new_id("rpt"),
        project_id=prj.id,
        title="Q1 Brief",
        subject="Sales",
        blocks=[
            ReportBlock(
                block_id="blk_1",
                kind=BlockKind.NARRATIVE_SECTION,
                title="Intro",
                order=1,
                payload={"markdown": "Hi"},
            )
        ],
        updated_at=now,
    )
    await parity_store.save_living_report(report)
    assert (await parity_store.get_latest_report(prj.id)) is not None
    pack = ResearchPack(
        pack_id="custom_p1",
        name="Custom",
        description="Test",
        trigger_keywords=["custom"],
        default_facets=["Overview"],
        entity_types=["Company"],
        relation_types=["competes_with"],
    )
    await parity_store.upsert_research_pack(pack)
    assert (await parity_store.get_research_pack("custom_p1")) is not None

    thr = await parity_store.create_thread("run thread", project_id=prj.id)
    run = Run(
        id=new_id("run"),
        thread_id=thr.id,
        project_id=prj.id,
        prompt="q",
        status="running",
        created_at=now,
        updated_at=now,
    )
    await parity_store.create_run(run)
    await parity_store.add_decision(
        Decision(
            id=new_id("dec"),
            run_id=run.id,
            project_id=prj.id,
            title="Ship",
            recommendation="Go",
            rationale="Clear",
            confidence="high",
            created_at=now,
        )
    )
    assert len(await parity_store.list_decisions(project_id=prj.id)) == 1
    assert run.id in await parity_store.recover_interrupted_runs()


async def test_postgres_embedding_dim_mismatch() -> None:
    pg_url = os.environ.get("OMNI_TEST_POSTGRES_URL")
    if not pg_url:
        pytest.skip("OMNI_TEST_POSTGRES_URL not set")

    import asyncpg

    from omni_bi.store.postgres_base import normalize_asyncpg_dsn
    from omni_bi.store.postgres_store import PostgresStore

    dsn = normalize_asyncpg_dsn(pg_url)
    base_dsn, _db = dsn.rsplit("/", 1)
    test_db = "vernier_test_dim"
    admin = await asyncpg.connect(f"{base_dsn}/postgres")
    try:
        await admin.execute(f'DROP DATABASE IF EXISTS "{test_db}" WITH (FORCE)')
        await admin.execute(f'CREATE DATABASE "{test_db}"')
    finally:
        await admin.close()

    try:
        target_dsn = f"{base_dsn}/{test_db}"
        os.environ["OMNI_DATABASE_URL"] = target_dsn
        cfg = Config(str(ROOT / "alembic.ini"))
        cfg.set_main_option("script_location", str(ROOT / "alembic"))
        await asyncio.to_thread(command.upgrade, cfg, "head")
        first = await PostgresStore.create(target_dsn, embedding_dim=TEST_DIM)
        await first.close()
        with pytest.raises(EmbeddingDimMismatchError):
            await PostgresStore.create(target_dsn, embedding_dim=TEST_DIM * 2)
    finally:
        os.environ.pop("OMNI_DATABASE_URL", None)
        admin = await asyncpg.connect(f"{base_dsn}/postgres")
        try:
            await admin.execute(f'DROP DATABASE IF EXISTS "{test_db}" WITH (FORCE)')
        finally:
            await admin.close()


async def test_postgres_project_memory_gin_index_includes_trigger_keywords() -> None:
    pg_url = os.environ.get("OMNI_TEST_POSTGRES_URL")
    if not pg_url:
        pytest.skip("OMNI_TEST_POSTGRES_URL not set")

    import asyncpg

    from omni_bi.store.postgres_base import normalize_asyncpg_dsn
    from omni_bi.store.postgres_store import PostgresStore

    dsn = normalize_asyncpg_dsn(pg_url)
    base_dsn, _db = dsn.rsplit("/", 1)
    test_db = "vernier_test_gin_idx"
    admin = await asyncpg.connect(f"{base_dsn}/postgres")
    try:
        await admin.execute(f'DROP DATABASE IF EXISTS "{test_db}" WITH (FORCE)')
        await admin.execute(f'CREATE DATABASE "{test_db}"')
    finally:
        await admin.close()

    try:
        target_dsn = f"{base_dsn}/{test_db}"
        os.environ["OMNI_DATABASE_URL"] = target_dsn
        cfg = Config(str(ROOT / "alembic.ini"))
        cfg.set_main_option("script_location", str(ROOT / "alembic"))
        await asyncio.to_thread(command.upgrade, cfg, "head")

        # Seed a stale index missing trigger_keywords_json and verify auto-recreation.
        conn = await asyncpg.connect(target_dsn)
        try:
            await conn.execute(
                "CREATE INDEX idx_project_memory_fts_gin ON project_memory USING GIN "
                "(to_tsvector('english', coalesce(title, '') || ' ' || coalesce(rule_text, '')))"
            )
        finally:
            await conn.close()

        pg = await PostgresStore.create(target_dsn, embedding_dim=TEST_DIM)
        try:
            async with pg.pool.acquire() as raw_conn:
                indexdef = await raw_conn.fetchval(
                    "SELECT indexdef FROM pg_indexes "
                    "WHERE schemaname = current_schema() AND indexname = 'idx_project_memory_fts_gin'"
                )
            assert indexdef is not None
            assert "trigger_keywords_json" in str(indexdef)
        finally:
            await pg.close()
    finally:
        os.environ.pop("OMNI_DATABASE_URL", None)
        admin = await asyncpg.connect(f"{base_dsn}/postgres")
        try:
            await admin.execute(f'DROP DATABASE IF EXISTS "{test_db}" WITH (FORCE)')
        finally:
            await admin.close()

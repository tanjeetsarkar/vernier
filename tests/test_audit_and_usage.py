"""M14.1 tests: migration 0009, append-only audit log, usage/cost telemetry, budgets, and dual-model routing."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
from alembic.config import Config

from alembic import command
from omni_bi.api.app import create_app
from omni_bi.config import Settings
from omni_bi.harness.context_manager import ContextManager
from omni_bi.harness.llm import ChatResponse, MockLLMClient, MockTurn, OpenAILLMClient
from omni_bi.harness.runner import RunManager
from omni_bi.models import Run, utcnow
from omni_bi.ontology.extractor import extract_triples_from_text
from omni_bi.pipeline.models import DlqRecord, PipelineRun, PipelineStage
from omni_bi.security.audit import format_audit_csv, format_audit_jsonl, record_audit_event
from omni_bi.services import build_llm, build_services
from omni_bi.store.sqlite_base import SCHEMA_VERSION
from omni_bi.store.sqlite_store import SQLiteStore
from omni_bi.telemetry_usage import (
    check_project_budget,
    estimate_cost_usd,
    record_usage,
    usage_scope,
)
from tests.conftest import TEST_DIM

ROOT = Path(__file__).resolve().parents[1]


def _alembic_cfg(db_path: Path) -> Config:
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "alembic"))
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_path.resolve()}")
    return cfg


def test_estimate_cost_usd_cloud_vs_local() -> None:
    assert estimate_cost_usd("gpt-4o-mini", 1_000_000, 1_000_000) == pytest.approx(0.75)
    assert estimate_cost_usd("openai/gpt-4o", 1_000_000, 0) == pytest.approx(2.50)
    assert estimate_cost_usd("ollama/qwen2.5:3b", 500_000, 500_000) == 0.0
    assert estimate_cost_usd("mock", 10_000, 10_000) == 0.0
    assert estimate_cost_usd("custom-local-model", 10_000, 10_000) == 0.0


async def test_audit_recording_redacts_secrets_and_exports(tmp_path: Path) -> None:
    store = SQLiteStore(tmp_path / "audit.db", embedding_dim=TEST_DIM)
    try:
        ev = await record_audit_event(
            store,
            action="secret.rotated",
            actor_id="owner",
            actor_role="admin",
            target_type="secret",
            target_id="apprise_urls",
            details={"value": "slack://AAA/BBB", "api_key": "sk-live-secret", "scope": "global"},
        )
        assert ev is not None
        listed = await store.list_audit_events(action="secret.rotated")
        assert len(listed) == 1
        assert listed[0].details["value"] == "[redacted]"
        assert listed[0].details["api_key"] == "[redacted]"
        assert listed[0].details["scope"] == "global"

        jsonl = format_audit_jsonl(listed)
        assert json.loads(jsonl.strip())["action"] == "secret.rotated"
        csv_text = format_audit_csv(listed)
        assert "event_id,timestamp,actor_id" in csv_text
        assert "secret.rotated" in csv_text
        assert "sk-live-secret" not in csv_text
    finally:
        await store.close()


async def test_dual_model_routing_primary_vs_fast(tmp_path: Path) -> None:
    store = SQLiteStore(tmp_path / "tier.db", embedding_dim=TEST_DIM)
    try:
        mock = MockLLMClient(
            script=[
                MockTurn(
                    content='{"triples":[{"source":"Acme","source_type":"Subject",'
                    '"relation":"COMPETES_WITH","target":"Beta","target_type":"Competitor",'
                    '"quote":"Acme competes with Beta"}]}'
                )
            ],
            model="primary-model",
            fast_model="fast-model",
            embedding_dim=TEST_DIM,
        )
        with usage_scope(store, project_id="prj_default", user_id="analyst1", run_id="run_1"):
            triples = await extract_triples_from_text("Acme competes with Beta.", llm=mock)
        assert len(triples) == 1
        assert mock.recorded_tiers == [("fast", "fast-model")]

        month = datetime.now(UTC).strftime("%Y-%m")
        summary = await store.summarize_usage(
            month=month,
            default_project_monthly_tokens=2_000_000,
            warn_at_percent=80,
            models={"primary": "primary-model", "fast": "fast-model"},
        )
        assert summary.total_tokens > 0
        assert summary.by_model[0].key == "fast-model"
        assert summary.by_user[0].key == "analyst1"

        # OpenAILLMClient routes `tier="fast"` to `fast_model`.
        client = OpenAILLMClient(
            "http://localhost:11434/v1",
            "ollama",
            "gpt-4o-mini",
            "nomic-embed-text",
            fast_model="qwen2.5:3b",
        )
        fake_create = AsyncMock(
            return_value=type(
                "C",
                (),
                {
                    "choices": [
                        type(
                            "Ch",
                            (),
                            {
                                "message": type(
                                    "M", (), {"content": "ok", "tool_calls": None}
                                )()
                            },
                        )()
                    ],
                    "usage": type("U", (), {"prompt_tokens": 5, "completion_tokens": 3})(),
                },
            )()
        )
        client._create_completion = fake_create  # type: ignore[method-assign]
        await client.chat([{"role": "user", "content": "hi"}], [], tier="fast")
        assert fake_create.call_args.args[1]["model"] == "qwen2.5:3b"
        await client.chat([{"role": "user", "content": "hi"}], [], tier="primary")
        assert fake_create.call_args.args[1]["model"] == "gpt-4o-mini"

        # ContextManager compression calls `tier="fast"` when non-mock client is passed.
        thread = await store.create_thread("Long chat")
        for i in range(4):
            now = utcnow()
            await store.create_run(
                Run(
                    id=f"run_cm_{i}",
                    thread_id=thread.id,
                    project_id="prj_default",
                    prompt=f"Q{i}",
                    status="completed",
                    final_answer=f"A{i}",
                    created_at=now,
                    updated_at=now,
                )
            )
            await store.update_run(f"run_cm_{i}", status="completed", final_answer=f"A{i}")
        cm = ContextManager(store, llm=client)
        mem = await cm.maybe_compress_thread_memory("prj_default", thread.id)
        assert mem is not None
        assert fake_create.call_args.args[1]["model"] == "qwen2.5:3b"

        # build_llm wires `fast_model` from config/llm.yaml.
        built = build_llm(
            Settings(omni_data_dir=tmp_path, llm_provider="openai", llm_model="primary-x")
        )
        assert isinstance(built, OpenAILLMClient)
        assert built.model == "primary-x"
        assert built.fast_model
        assert isinstance(ChatResponse(content="x"), ChatResponse)
    finally:
        await store.close()


async def test_budget_enforcement_and_admin_endpoints(tmp_path: Path) -> None:
    settings = Settings(
        omni_data_dir=tmp_path,
        store_backend="sqlite",
        blob_backend="local",
        bus_backend="memory",
        llm_provider="mock",
        omni_bi_auth_mode="forward_auth",
    )
    services = await build_services(settings, llm=MockLLMClient())
    app = create_app(settings, services=services)
    try:
        app.state.services = services
        app.state.runs = RunManager(services)
        await services.store.set_project_monthly_budget("prj_default", 1000)

        await record_usage(
            services.store,
            event_kind="llm",
            project_id="prj_default",
            user_id="bob",
            model="gpt-4o-mini",
            tier="primary",
            prompt_tokens=600,
            completion_tokens=250,
            latency_ms=120,
        )
        warn_status = await check_project_budget(services.store, settings, "prj_default")
        assert warn_status.warn is True
        assert warn_status.exceeded is False
        assert warn_status.percent_used == 85.0

        await record_usage(
            services.store,
            event_kind="run",
            project_id="prj_default",
            user_id="bob",
            latency_ms=450,
        )
        # Seed a pipeline run + DLQ record for DLQ rate verification.
        now = utcnow()
        pr = await services.store.create_pipeline_run(
            PipelineRun(
                run_id="pr_1",
                project_id="prj_default",
                source_id="src_1",
                idempotency_key="idem_1",
                stage=PipelineStage.READY,
                started_at=now,
            )
        )
        await services.store.add_dlq_records(
            [
                DlqRecord(
                    dlq_id="dlq_1",
                    pipeline_run_id=pr.run_id,
                    source_id="src_1",
                    row_index=0,
                    raw_payload_json='{"a":1}',
                    error_code="schema",
                    error_detail="bad row",
                    created_at=now,
                )
            ]
        )
        # Push tokens over budget.
        await record_usage(
            services.store,
            event_kind="llm",
            project_id="prj_default",
            user_id="bob",
            model="gpt-4o-mini",
            tier="primary",
            prompt_tokens=200,
            completion_tokens=0,
        )
        thread = await services.store.create_thread("Blocked thread")

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            analyst = {"Remote-User": "bob", "Remote-Groups": "analyst"}
            admin = {"Remote-User": "dave", "Remote-Groups": "admin"}

            # Over-budget project blocks new run with 429.
            blocked = await client.post(
                f"/v1/threads/{thread.id}/runs?project_id=prj_default",
                headers=analyst,
                json={"prompt": "Should be blocked"},
            )
            assert blocked.status_code == 429

            # Non-admin blocked from /v1/admin/* endpoints.
            assert (await client.get("/v1/admin/audit", headers=analyst)).status_code == 403
            assert (await client.get("/v1/admin/usage", headers=analyst)).status_code == 403

            # Viewer/Analyst can read own project budget pill endpoint.
            pill = await client.get("/v1/projects/prj_default/usage", headers=analyst)
            assert pill.status_code == 200
            assert pill.json()["exceeded"] is True

            # Admin receives global usage summary with DLQ rate & latency.
            usage_res = await client.get("/v1/admin/usage", headers=admin)
            assert usage_res.status_code == 200
            data = usage_res.json()
            assert data["total_tokens"] == 1050
            assert data["avg_run_latency_ms"] == 450.0
            assert data["dlq_rate"] == 1.0
            assert data["by_project"][0]["exceeded"] is True

            # Audit log exports JSON, JSONL, and CSV.
            await record_audit_event(
                services.store,
                action="config.updated",
                actor_id="dave",
                actor_role="admin",
                target_id="prj_default",
            )
            j = await client.get("/v1/admin/audit", headers=admin)
            assert j.status_code == 200 and len(j.json()) >= 1
            jl = await client.get("/v1/admin/audit?format=jsonl", headers=admin)
            assert jl.status_code == 200
            assert "application/x-ndjson" in jl.headers["content-type"]
            csv_res = await client.get("/v1/admin/audit?format=csv", headers=admin)
            assert csv_res.status_code == 200
            assert "text/csv" in csv_res.headers["content-type"]

            # Unlimited budget (0) allows runs again.
            await services.store.set_project_monthly_budget("prj_default", 0)
            allowed = await client.get("/v1/projects/prj_default/usage", headers=analyst)
            assert allowed.json()["exceeded"] is False
    finally:
        await services.close()


def test_migration_0009_upgrade_and_downgrade(tmp_path: Path) -> None:
    db_path = tmp_path / "mig0009.db"
    cfg = _alembic_cfg(db_path)
    command.upgrade(cfg, "0008_v1_2_session_and_governance")
    command.upgrade(cfg, "head")
    with sqlite3.connect(db_path) as conn:
        tables = {str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert "local_users" in tables
        proj_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(projects)")}
        assert "monthly_token_budget" in proj_cols
        ver = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        assert ver == (str(SCHEMA_VERSION),)

    command.downgrade(cfg, "0008_v1_2_session_and_governance")
    with sqlite3.connect(db_path) as conn:
        tables = {str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert "local_users" not in tables
        proj_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(projects)")}
        assert "monthly_token_budget" not in proj_cols
        ver = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        assert ver == ("10",)

    command.upgrade(cfg, "head")

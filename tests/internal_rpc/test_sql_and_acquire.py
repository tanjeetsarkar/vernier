"""Integration tests for `/internal/v1/*` SQL scoping, SSRF, approvals CAS, audit, and commit."""

from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path

import httpx
from pydantic import SecretStr

from omni_bi.api.app import create_app
from omni_bi.config import Settings
from omni_bi.harness.llm import MockLLMClient
from omni_bi.models import (
    Document,
    Run,
    WorkspaceSettings,
    new_id,
    utcnow,
)
from omni_bi.security.auth import AuthPrincipal
from omni_bi.security.principal_jwt import sign_principal_token
from omni_bi.services import build_services
from tests.conftest import TEST_DIM
from tests.helpers import fake_fetcher
from vernier_contracts.principal import PRINCIPAL_HEADER, canonical_args_digest

TEST_SECRET = "k" * 48
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


async def _setup(tmp_path: Path):
    settings = Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        omni_data_dir=tmp_path / "data",
        store_backend="sqlite",
        blob_backend="local",
        bus_backend="memory",
        llm_provider="mock",
        embedding_dim=TEST_DIM,
        internal_jwt_secret=SecretStr(TEST_SECRET),
    )
    fetcher = fake_fetcher({}, dns={"169.254.169.254": "169.254.169.254", "127.0.0.1": "127.0.0.1"})
    services = await build_services(settings, llm=MockLLMClient(), fetcher=fetcher)
    await services.store.set_workspace_settings(WorkspaceSettings(web_search_enabled=True))
    app = create_app(settings, services=services)
    app.state.services = services
    return settings, services, app


def _hdr(settings: Settings, project_id: str, role: str = "analyst", sub: str = "alice") -> dict[str, str]:
    tok = sign_principal_token(
        AuthPrincipal(subject=sub, role=role),  # type: ignore[arg-type]
        settings,
        project_id=project_id,
    )
    return {PRINCIPAL_HEADER: f"Bearer {tok}"}


async def test_sql_scoping_ssrf_and_action_separation(tmp_path: Path) -> None:
    settings, svc, app = await _setup(tmp_path)
    try:
        other_prj = await svc.store.create_project("Secret Project")
        ing_a = await svc.ingest(
            "local_dataset", {"path": str(FIXTURES / "sample_sales.csv")}, project_id="prj_default"
        )
        ds_a = ing_a.datasets[0]
        await svc.ingest(
            "local_dataset",
            {"path": str(FIXTURES / "sample_sales.csv"), "name": "other_secret_sales"},
            project_id=other_prj.id,
        )

        # Create a doc in the other project to verify observed_ids spoofing is stripped.
        secret_doc = Document(
            id=new_id("doc"),
            source_plugin="test",
            source_uri="https://secret.example/x",
            title="Secret",
            content_md="classified",
            content_hash=hashlib.sha256(b"classified").hexdigest(),
            ingested_at=utcnow(),
        )
        await svc.store.add_document(secret_doc, project_id=other_prj.id)

        headers = _hdr(settings, "prj_default")
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            # Allowed project dataset SQL succeeds
            ok_sql = await client.post(
                "/internal/v1/tools/execute",
                headers=headers,
                json={
                    "tool_name": "duckdb_sql",
                    "args": {"sql": f"SELECT COUNT(*) AS n FROM {ds_a.name}"},
                },
            )
            assert ok_sql.status_code == 200
            assert ok_sql.json()["ok"] is True
            assert ok_sql.json()["data"]["rows"] == [[ds_a.row_count]]

            # Cross-project dataset SQL rejected
            cross_sql = await client.post(
                "/internal/v1/tools/execute",
                headers=headers,
                json={
                    "tool_name": "duckdb_sql",
                    "args": {"sql": "SELECT COUNT(*) FROM other_secret_sales"},
                },
            )
            assert cross_sql.status_code == 200
            assert cross_sql.json()["ok"] is False

            # DDL / file read blocked by sql_guard
            bad_sql = await client.post(
                "/internal/v1/tools/execute",
                headers=headers,
                json={
                    "tool_name": "duckdb_sql",
                    "args": {"sql": "SELECT * FROM read_csv_auto('/etc/passwd')"},
                },
            )
            assert bad_sql.status_code == 200
            assert bad_sql.json()["ok"] is False

            # SSRF to AWS metadata IP & loopback blocked by SafeFetcher
            for target in ("http://169.254.169.254/latest/meta-data/", "http://127.0.0.1:8000/healthz"):
                ssrf = await client.post(
                    "/internal/v1/tools/execute",
                    headers=headers,
                    json={
                        "tool_name": "web_fetch",
                        "args": {"url": target},
                        "observed_urls": [target],
                    },
                )
                assert ssrf.status_code == 200
                assert ssrf.json()["ok"] is False
                assert "blocked" in (ssrf.json()["error"] or "").lower()

            # Action plugins cannot execute via /tools/execute
            act = await client.post(
                "/internal/v1/tools/execute",
                headers=headers,
                json={"tool_name": "export_report", "args": {"decision_id": "dec_x"}},
            )
            assert act.status_code == 403

            # Spoofed foreign-project observed_id rejected by record_decision
            dec = await client.post(
                "/internal/v1/tools/execute",
                headers=headers,
                json={
                    "tool_name": "record_decision",
                    "observed_ids": [secret_doc.id],
                    "args": {
                        "title": "Bad",
                        "recommendation": "Wait",
                        "rationale": "Test",
                        "confidence": "low",
                        "evidence_ids": [secret_doc.id],
                    },
                },
            )
            assert dec.status_code == 200
            assert dec.json()["ok"] is False
            assert "not observed" in (dec.json()["error"] or "").lower()
    finally:
        await svc.close()


async def test_approvals_actions_cas_audit_and_run_commit(tmp_path: Path) -> None:
    settings, svc, app = await _setup(tmp_path)
    try:
        other_prj = await svc.store.create_project("Other")
        thr = await svc.store.create_thread("t")
        run = Run(
            id=new_id("run"),
            thread_id=thr.id,
            project_id="prj_default",
            prompt="Summarize sales and decide",
            status="running",
            created_at=utcnow(),
            updated_at=utcnow(),
        )
        await svc.store.create_run(run)

        ing = await svc.ingest(
            "local_dataset", {"path": str(FIXTURES / "sample_sales.csv")}, project_id="prj_default"
        )
        ds = ing.datasets[0]
        foreign_doc = Document(
            id=new_id("doc"),
            source_plugin="test",
            source_uri="https://foreign.example/doc",
            title="Foreign",
            content_md="nope",
            content_hash=hashlib.sha256(b"nope").hexdigest(),
            ingested_at=utcnow(),
        )
        await svc.store.add_document(foreign_doc, project_id=other_prj.id)

        headers = _hdr(settings, "prj_default", role="analyst", sub="alice-agent")
        other_headers = _hdr(settings, other_prj.id, role="analyst", sub="mallory")
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            # Record a real decision so export_report has a valid dec_id
            dec_resp = await client.post(
                "/internal/v1/tools/execute",
                headers=headers,
                json={
                    "tool_name": "record_decision",
                    "run_id": run.id,
                    "observed_ids": [ds.id],
                    "args": {
                        "title": "Shift allocation",
                        "recommendation": "Increase capacity",
                        "rationale": "Measured from sales dataset",
                        "confidence": "medium",
                        "evidence_ids": [ds.id],
                    },
                },
            )
            assert dec_resp.status_code == 200 and dec_resp.json()["ok"] is True
            dec_id = dec_resp.json()["decision"]["id"]

            action_args = {"decision_id": dec_id, "format": "md"}
            digest = canonical_args_digest(action_args)

            # Create approval via /internal/v1/approvals
            apr_resp = await client.post(
                "/internal/v1/approvals",
                headers=headers,
                json={
                    "run_id": run.id,
                    "action_plugin": "export_report",
                    "action_args": action_args,
                    "reason": "Export brief",
                },
            )
            assert apr_resp.status_code == 201
            apr_id = apr_resp.json()["approval_id"]
            assert apr_resp.json()["args_digest"] == digest

            # Cross-project GET approval -> 404
            assert (
                await client.get(f"/internal/v1/approvals/{apr_id}", headers=other_headers)
            ).status_code == 404

            # Pending approval cannot execute -> 403
            pending_exec = await client.post(
                "/internal/v1/actions/execute",
                headers=headers,
                json={
                    "approval_id": apr_id,
                    "action_name": "export_report",
                    "args": action_args,
                    "args_digest": digest,
                    "run_id": run.id,
                },
            )
            assert pending_exec.status_code == 403

            # Approve it, verify tampered args -> 403
            assert await svc.store.resolve_approval(apr_id, "approved", "ok")
            tampered_exec = await client.post(
                "/internal/v1/actions/execute",
                headers=headers,
                json={
                    "approval_id": apr_id,
                    "action_name": "export_report",
                    "args": {"decision_id": dec_id, "format": "html"},
                    "args_digest": digest,
                    "run_id": run.id,
                },
            )
            assert tampered_exec.status_code == 403

            # Concurrent approved action calls: exactly one 200 and one 409 (CAS replay guard)
            payload = {
                "approval_id": apr_id,
                "action_name": "export_report",
                "args": action_args,
                "args_digest": digest,
                "run_id": run.id,
            }
            r1, r2 = await asyncio.gather(
                client.post("/internal/v1/actions/execute", headers=headers, json=payload),
                client.post("/internal/v1/actions/execute", headers=headers, json=payload),
            )
            assert sorted([r1.status_code, r2.status_code]) == [200, 409]

            # Audit event appended via /internal/v1/audit/events uses JWT actor & project
            aud_resp = await client.post(
                "/internal/v1/audit/events",
                headers=headers,
                json={
                    "action": "config.updated",
                    "target_type": "harness",
                    "target_id": run.id,
                    "outcome": "ok",
                    "details": {"step": 1},
                },
            )
            assert aud_resp.status_code == 202
            audits = await svc.store.list_audit_events(project_id="prj_default")
            assert any(
                e.action == "action.executed" and e.actor_id == "alice-agent" and e.actor_role == "analyst"
                for e in audits
            )
            assert any(
                e.action == "config.updated" and e.actor_id == "alice-agent" and e.project_id == "prj_default"
                for e in audits
            )

            # Commit run scrubs foreign_doc id, patches living report, completes run, emits event
            commit_resp = await client.post(
                f"/internal/v1/runs/{run.id}/commit",
                headers=headers,
                json={
                    "final_answer": f"Summary backed by {ds.id} and bogus {foreign_doc.id}.",
                    "observed_ids": [ds.id, foreign_doc.id],
                    "update_living_report": True,
                },
            )
            assert commit_resp.status_code == 200
            body = commit_resp.json()
            assert body["status"] == "completed"
            assert foreign_doc.id in body["unverified_ids"]
            assert "unverified-source" in body["final_answer"]
            assert foreign_doc.id not in body["final_answer"]
            assert body["report_version"] == 1

            events = await svc.store.list_events(run.id)
            event_types = [e.event_type for e in events]
            assert "report_patched" in event_types
            assert "run_completed" in event_types
    finally:
        await svc.close()

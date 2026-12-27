"""Test that `/internal/v1/runs/{run_id}/commit` extracts ontology when Harness omits triples."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
from pydantic import SecretStr

from omni_bi.api.app import create_app
from omni_bi.config import Settings
from omni_bi.harness.llm import MockLLMClient, MockTurn
from omni_bi.models import Run, new_id, utcnow
from omni_bi.security.auth import AuthPrincipal
from omni_bi.security.principal_jwt import sign_principal_token
from omni_bi.services import build_services
from tests.conftest import TEST_DIM
from vernier_contracts.principal import PRINCIPAL_HEADER

TEST_SECRET = "o" * 48


async def test_commit_run_extracts_ontology_when_triples_omitted(tmp_path: Path) -> None:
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
    triple_payload = json.dumps(
        {
            "triples": [
                {
                    "source": "Acme Corp",
                    "source_type": "Company",
                    "relation": "OWNS",
                    "target": "Cloud Platform",
                    "target_type": "Product",
                    "quote": "Acme Corp owns Cloud Platform.",
                }
            ]
        }
    )
    svc = await build_services(
        settings, llm=MockLLMClient([MockTurn(content=triple_payload)])
    )
    try:
        app = create_app(settings, services=svc)
        app.state.services = svc
        thr = await svc.store.create_thread("ontology")
        run = Run(
            id=new_id("run"),
            thread_id=thr.id,
            project_id="prj_default",
            prompt="Analyze Acme Corp",
            status="running",
            created_at=utcnow(),
            updated_at=utcnow(),
        )
        await svc.store.create_run(run)
        tok = sign_principal_token(
            AuthPrincipal(subject="alice", role="analyst"),
            settings,
            project_id="prj_default",
            run_id=run.id,
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            resp = await client.post(
                f"/internal/v1/runs/{run.id}/commit",
                headers={PRINCIPAL_HEADER: f"Bearer {tok}"},
                json={
                    "final_answer": "Acme Corp owns Cloud Platform.",
                    "observed_ids": [],
                    "update_living_report": True,
                },
            )
        assert resp.status_code == 200
        body = resp.json()
        assert body["ontology_nodes_added"] == 2
        assert body["ontology_edges_added"] == 1

        nodes = await svc.store.list_ontology_nodes("prj_default")
        edges = await svc.store.list_ontology_edges("prj_default")
        assert len(nodes) == 2 and len(edges) == 1
        events = await svc.store.list_events(run.id)
        assert any(e.event_type == "ontology_updated" for e in events)
    finally:
        await svc.close()

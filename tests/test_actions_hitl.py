"""Milestone 5.1 tests: `trigger_workflow` (HMAC-SHA256) and `notify` (Apprise) HITL gates."""

from __future__ import annotations

import hashlib
import hmac
import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
import pytest
from pydantic import SecretStr

from omni_bi.config import Settings
from omni_bi.harness.engine import args_digest
from omni_bi.harness.events import EventBus
from omni_bi.harness.llm import MockLLMClient, MockTurn
from omni_bi.harness.runner import RunManager
from omni_bi.models import Decision, utcnow
from omni_bi.net.egress import SafeFetcher
from omni_bi.plugins.actions.notify import NotifyAction, NotifyInput
from omni_bi.plugins.actions.trigger_workflow import (
    SIGNATURE_HEADER,
    TriggerWorkflowAction,
    TriggerWorkflowInput,
)
from omni_bi.services import build_services
from omni_bi.store.sqlite_store import SQLiteStore


async def test_trigger_workflow_hmac_and_hitl_approval_pause(tmp_path: Path) -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json={"accepted": True})

    secret = "whsec_test_signing_key"
    settings = Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        omni_data_dir=tmp_path,
        store_backend="sqlite",
        blob_backend="local",
        bus_backend="memory",
        harness_mode="inprocess",
        llm_provider="mock",
        workflow_webhook_url="https://hooks.example.com/n8n/vernier",
        workflow_webhook_secret=SecretStr(secret),
        workflow_allow_private_hosts=False,
    )
    fetcher = SafeFetcher(
        resolver=lambda host: ["93.184.216.34"],
        transport=httpx.MockTransport(handler),
    )
    llm = MockLLMClient(
        script=[
            MockTurn(
                tool_calls=[
                    {
                        "name": "trigger_workflow",
                        "arguments": {
                            "summary": "Q3 Northeast revenue dropped 24.6%",
                            "metrics": {"ne_q3_delta_pct": -24.6},
                            "provenance_urls": ["https://example.com/report"],
                        },
                    }
                ]
            ),
            MockTurn(content="Workflow triggered after your approval."),
        ]
    )
    services = await build_services(settings, llm=llm, fetcher=fetcher)
    try:
        thread = await services.store.create_thread("Workflow test")
        manager = RunManager(services, EventBus(services.store))
        run = await manager.start(thread.id, "Send summary to n8n")
        await manager.wait(run.id)

        paused = await services.store.get_run(run.id)
        assert paused is not None and paused.status == "awaiting_approval"
        assert captured == [], "action must NEVER fire before explicit approval"

        approvals = await services.store.list_approvals(status="pending", run_id=run.id)
        assert len(approvals) == 1
        approval = approvals[0]
        assert approval.action_plugin == "trigger_workflow"
        assert approval.args_digest == args_digest(approval.action_args)

        await manager.decide(approval.id, "approved", "go ahead")
        await manager.wait(run.id)

        done = await services.store.get_run(run.id)
        assert done is not None and done.status == "completed"
        assert len(captured) == 1

        req = captured[0]
        expected_sig = "sha256=" + hmac.new(secret.encode(), req.content, hashlib.sha256).hexdigest()
        assert req.headers[SIGNATURE_HEADER] == expected_sig
        body = json.loads(req.content)
        assert body["approval_id"] == approval.id
        assert body["metrics"] == {"ne_q3_delta_pct": -24.6}
        assert body["provenance_urls"] == ["https://example.com/report"]
    finally:
        await services.close()


async def test_trigger_workflow_blocks_private_host_by_default(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        omni_data_dir=tmp_path,
        store_backend="sqlite",
        blob_backend="local",
        bus_backend="memory",
        harness_mode="inprocess",
        llm_provider="mock",
        workflow_webhook_url="http://127.0.0.1:5678/webhook/test",
        workflow_allow_private_hosts=False,
    )
    services = await build_services(settings, llm=MockLLMClient())
    try:
        action = TriggerWorkflowAction()
        assert action.requires_approval is True
        res = await action.execute(
            services.context(), TriggerWorkflowInput(summary="Test SSRF guard")
        )
        assert not res.ok
        assert res.error and "blocked" in res.error
    finally:
        await services.close()


async def test_trigger_workflow_rejects_tampered_args_digest(tmp_path: Path) -> None:
    called = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(200)

    settings = Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        omni_data_dir=tmp_path,
        store_backend="sqlite",
        blob_backend="local",
        bus_backend="memory",
        harness_mode="inprocess",
        llm_provider="mock",
        workflow_webhook_url="https://hooks.example.com/n8n",
    )
    fetcher = SafeFetcher(
        resolver=lambda host: ["93.184.216.34"],
        transport=httpx.MockTransport(handler),
    )
    llm = MockLLMClient(
        script=[
            MockTurn(
                tool_calls=[
                    {
                        "name": "trigger_workflow",
                        "arguments": {"summary": "Original summary"},
                    }
                ]
            ),
            MockTurn(content="Stopped because args changed."),
        ]
    )
    services = await build_services(settings, llm=llm, fetcher=fetcher)
    try:
        thread = await services.store.create_thread("Tamper test")
        manager = RunManager(services, EventBus(services.store))
        run = await manager.start(thread.id, "Send")
        await manager.wait(run.id)
        approval = (await services.store.list_approvals(status="pending", run_id=run.id))[0]

        # Tamper action_args directly in SQLite without updating args_digest.
        assert isinstance(services.store, SQLiteStore)
        sqlite_store = services.store
        tampered = json.dumps({"summary": "TAMPERED SUMMARY"})
        await sqlite_store._call(
            lambda: sqlite_store._conn.execute(
                "UPDATE approvals SET action_args_json=? WHERE id=?", (tampered, approval.id)
            )
        )
        await manager.decide(approval.id, "approved")
        await manager.wait(run.id)

        updated = await services.store.get_approval(approval.id)
        assert updated is not None and updated.execution_status == "failed"
        assert called is False
    finally:
        await services.close()


async def test_notify_action_dispatches_via_apprise_and_requires_approval(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        omni_data_dir=tmp_path,
        store_backend="sqlite",
        blob_backend="local",
        bus_backend="memory",
        harness_mode="inprocess",
        llm_provider="mock",
        apprise_urls=SecretStr("json://hooks.example.com/alert"),
    )
    services = await build_services(settings, llm=MockLLMClient())
    try:
        dec = Decision(
            id="dec_notify_test",
            run_id="run_x",
            project_id="prj_default",
            title="Shift volume",
            recommendation="Add Gulf Freight",
            rationale="Port strike risk",
            confidence="high",
            created_at=utcnow(),
        )
        await services.store.create_thread("Notify thread")
        from omni_bi.models import Run

        await services.store.create_run(
            Run(
                id="run_x",
                thread_id=(await services.store.list_threads())[0].id,
                project_id="prj_default",
                prompt="test",
                created_at=utcnow(),
                updated_at=utcnow(),
            )
        )
        await services.store.add_decision(dec)

        action = NotifyAction()
        assert action.requires_approval is True

        fake_client = MagicMock()
        fake_client.add.return_value = True
        fake_client.notify.return_value = True
        with patch("omni_bi.plugins.actions.notify.apprise.Apprise", return_value=fake_client):
            res = await action.execute(
                services.context(run_id="run_x"),
                NotifyInput(
                    title="Revenue Alert",
                    body="Northeast dipped 24%",
                    severity="warning",
                    decision_id=dec.id,
                ),
            )
        assert res.ok
        assert res.data["channels"] == 1
        fake_client.add.assert_called_once_with("json://hooks.example.com/alert")
        fake_client.notify.assert_called_once()
        assert "Add Gulf Freight" in fake_client.notify.call_args.kwargs["body"]
    finally:
        await services.close()


@pytest.mark.parametrize("plugin_name", ["trigger_workflow", "notify"])
def test_action_plugins_discovered_with_requires_approval(tmp_path: Path, plugin_name: str) -> None:
    from omni_bi.plugins.registry import PluginRegistry

    registry = PluginRegistry.discover(Settings(omni_data_dir=tmp_path, llm_provider="mock"))
    assert plugin_name in registry.actions
    assert registry.actions[plugin_name].requires_approval is True

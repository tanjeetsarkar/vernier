"""Unit tests for unauthenticated `/healthz` and `/readyz` probe endpoints."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

from omni_bi import __version__
from omni_bi.api.app import create_app
from omni_bi.config import Settings
from omni_bi.models import utcnow
from omni_bi.services import build_services
from tests.conftest import TEST_DIM
from tests.helpers import FakeSearch, fake_fetcher


async def _make_app_client(settings: Settings):
    svc = await build_services(settings, fetcher=fake_fetcher({}), search=FakeSearch())
    app = create_app(settings=settings, services=svc)
    transport = httpx.ASGITransport(app=app)
    client = httpx.AsyncClient(transport=transport, base_url="http://test")
    return app, svc, client


async def test_healthz_is_unauthenticated_and_returns_version(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        omni_data_dir=tmp_path / "data",
        store_backend="sqlite",
        blob_backend="local",
        bus_backend="memory",
        omni_api_key="super-secret-key",
        llm_provider="mock",
        embedding_dim=TEST_DIM,
    )
    app, svc, client = await _make_app_client(settings)
    async with app.router.lifespan_context(app), client:
        resp = await client.get("/healthz")
    await svc.close()
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "version": __version__}


async def test_readyz_returns_503_before_services_attached(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        omni_data_dir=tmp_path / "data",
        store_backend="sqlite",
        blob_backend="local",
        bus_backend="memory",
        llm_provider="mock",
        embedding_dim=TEST_DIM,
    )
    app = create_app(settings=settings)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/readyz")
    assert resp.status_code == 503
    assert resp.json()["status"] == "not_ready"
    assert resp.json()["db"] == "unavailable"


async def test_readyz_ok_with_db_only_when_worker_not_required(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        omni_data_dir=tmp_path / "data",
        store_backend="sqlite",
        blob_backend="local",
        bus_backend="memory",
        omni_api_key="secret",
        llm_provider="mock",
        omni_readyz_require_worker=False,
        embedding_dim=TEST_DIM,
    )
    app, svc, client = await _make_app_client(settings)
    async with app.router.lifespan_context(app), client:
        resp = await client.get("/readyz")
    await svc.close()
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ready"
    assert body["db"] == "ok"
    assert body["worker"] == "missing"
    assert body["llm"] == "skipped"


async def test_readyz_returns_503_when_db_ping_fails(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        omni_data_dir=tmp_path / "data",
        store_backend="sqlite",
        blob_backend="local",
        bus_backend="memory",
        llm_provider="mock",
        embedding_dim=TEST_DIM,
    )
    app, svc, client = await _make_app_client(settings)
    async with app.router.lifespan_context(app), client:
        with patch.object(svc.store, "ping", side_effect=RuntimeError("db down")):
            resp = await client.get("/readyz")
    await svc.close()
    assert resp.status_code == 503
    assert resp.json()["db"] == "error"
    assert resp.json()["status"] == "not_ready"


async def test_readyz_checks_worker_heartbeat_when_required(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        omni_data_dir=tmp_path / "data",
        store_backend="sqlite",
        blob_backend="local",
        bus_backend="memory",
        llm_provider="mock",
        omni_readyz_require_worker=True,
        worker_heartbeat_ttl_seconds=60.0,
        embedding_dim=TEST_DIM,
    )
    app, svc, client = await _make_app_client(settings)
    async with app.router.lifespan_context(app), client:
        missing = await client.get("/readyz")
        assert missing.status_code == 503
        assert missing.json()["worker"] == "missing"

        await svc.store.set_worker_heartbeat(utcnow() - timedelta(seconds=120))
        stale = await client.get("/readyz")
        assert stale.status_code == 503
        assert stale.json()["worker"] == "stale"

        await svc.store.set_worker_heartbeat(utcnow())
        healthy = await client.get("/readyz")
        assert healthy.status_code == 200
        assert healthy.json()["worker"] == "ok"
        assert healthy.json()["worker_age_seconds"] is not None
    await svc.close()


async def test_readyz_optional_llm_probe(tmp_path: Path) -> None:
    mock_settings = Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        omni_data_dir=tmp_path / "mock_data",
        store_backend="sqlite",
        blob_backend="local",
        bus_backend="memory",
        llm_provider="mock",
        omni_readyz_check_llm=True,
        embedding_dim=TEST_DIM,
    )
    app, svc, client = await _make_app_client(mock_settings)
    async with app.router.lifespan_context(app), client:
        resp = await client.get("/readyz")
    await svc.close()
    assert resp.status_code == 200
    assert resp.json()["llm"] == "skipped"

    live_settings = Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        omni_data_dir=tmp_path / "live_data",
        store_backend="sqlite",
        blob_backend="local",
        bus_backend="memory",
        llm_provider="openai",
        llm_base_url="http://llm.internal/v1",
        omni_readyz_check_llm=True,
        embedding_dim=TEST_DIM,
    )
    app, svc, client = await _make_app_client(live_settings)
    ok_response = httpx.Response(200, json={"data": []})
    async with app.router.lifespan_context(app), client:
        with patch(
            "omni_bi.api.routes.health._check_llm", new=AsyncMock(return_value="ok")
        ):
            ok = await client.get("/readyz")
        with patch(
            "omni_bi.api.routes.health._check_llm", new=AsyncMock(return_value="unreachable")
        ):
            down = await client.get("/readyz")
    await svc.close()
    assert ok.status_code == 200
    assert ok.json()["llm"] == "ok"
    assert down.status_code == 503
    assert down.json()["llm"] == "unreachable"

    # Exercise `_check_llm` directly against an offline mock transport.
    from omni_bi.api.routes.health import _check_llm

    ok_client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _req: ok_response), base_url="http://llm.internal"
    )
    with patch("omni_bi.api.routes.health.httpx.AsyncClient", return_value=ok_client):
        assert await _check_llm(live_settings) == "ok"

    def _fail(_req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    err_client = httpx.AsyncClient(
        transport=httpx.MockTransport(_fail), base_url="http://llm.internal"
    )
    with patch("omni_bi.api.routes.health.httpx.AsyncClient", return_value=err_client):
        assert await _check_llm(live_settings) == "unreachable"

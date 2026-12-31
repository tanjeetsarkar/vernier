"""FastAPI application factory: `/v1` API, SSE streams, and the built web UI on one port."""

from __future__ import annotations

import asyncio
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from fastapi import Depends, FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from omni_bi import __version__
from omni_bi.api.deps import require_api_key
from omni_bi.api.routes import (
    admin,
    approvals,
    auth,
    batches,
    datasets,
    decisions,
    documents,
    extensions,
    health,
    ingest,
    internal_plugins,
    internal_rpc,
    investigation,
    learning,
    onboarding,
    ontology,
    pipelines,
    plugins,
    projects,
    reports,
    runs,
    semantic,
    skills,
    threads,
    watches,
    workspace,
)
from omni_bi.api.routes import settings as settings_routes
from omni_bi.config import Settings
from omni_bi.harness.runner import RunManager
from omni_bi.investigation.manager import InvestigationManager
from omni_bi.services import Services, build_services
from omni_bi.store.base import ProjectConflictError, ProjectNotFoundError, SourceNotFoundError
from omni_bi.store.duckdb_entities import block_entity_names


def _find_web_dist() -> Path:
    candidates = (
        Path(__file__).resolve().parents[3] / "web" / "dist",
        Path(sys.prefix).parent / "web" / "dist",
        Path.cwd() / "web" / "dist",
    )
    for candidate in candidates:
        resolved = candidate.resolve()
        if (resolved / "index.html").is_file():
            return resolved
    return candidates[0]


WEB_DIST = _find_web_dist()


def create_app(settings: Settings | None = None, services: Services | None = None) -> FastAPI:
    settings = settings or (services.settings if services else Settings())

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        svc = services or await build_services(settings)
        app.state.services = svc
        app.state.runs = RunManager(svc)
        transforms = InvestigationManager(svc, svc.store, block_entity_names)
        app.state.investigation = transforms
        await app.state.runs.recover()
        await transforms.store.recover_transform_jobs()
        stop_settings = asyncio.Event()
        settings_task: asyncio.Task[None] | None = None
        if svc.bus is not None and callable(getattr(svc.bus, "subscribe_control", None)):
            settings_task = asyncio.create_task(
                svc.runtime_config.listen_loop(svc.bus, svc.store, stop_settings),
                name="core-settings-reload",
            )
        try:
            yield
        finally:
            stop_settings.set()
            if settings_task is not None:
                settings_task.cancel()
                with suppress(asyncio.CancelledError):
                    await settings_task
            await transforms.shutdown()
            await app.state.runs.shutdown()
            if services is None:
                await svc.close()

    app = FastAPI(
        title="Omni-BI",
        version=__version__,
        summary="Local-first hybrid BI: ingest, investigate with a bounded LLM harness, visualize, decide.",
        lifespan=lifespan,
    )
    app.include_router(auth.public_router, prefix="/v1")
    guarded = [Depends(require_api_key)]
    for module in (
        admin,
        auth,
        ingest,
        investigation,
        learning,
        onboarding,
        ontology,
        documents,
        datasets,
        threads,
        runs,
        approvals,
        batches,
        decisions,
        pipelines,
        plugins,
        extensions,
        projects,
        reports,
        workspace,
        semantic,
        settings_routes,
        skills,
        watches,
    ):
        app.include_router(module.router, prefix="/v1", dependencies=guarded)

    @app.exception_handler(ProjectNotFoundError)
    @app.exception_handler(SourceNotFoundError)
    async def not_found(_: Request, exc: Exception) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=404)

    @app.exception_handler(ProjectConflictError)
    async def project_conflict(_: Request, exc: Exception) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=409)

    app.include_router(internal_rpc.router, prefix="/internal/v1")
    app.include_router(internal_plugins.router, prefix="/internal/v1")
    app.include_router(internal_rpc.reissue_router, prefix="/internal/v1")
    app.include_router(health.router)

    if WEB_DIST.is_dir():
        app.mount("/assets", StaticFiles(directory=WEB_DIST / "assets"), name="assets")

        @app.get("/{path:path}", include_in_schema=False)
        async def spa(path: str) -> FileResponse:
            candidate = (WEB_DIST / path).resolve()
            if path and candidate.is_file() and candidate.is_relative_to(WEB_DIST):
                return FileResponse(candidate)
            return FileResponse(WEB_DIST / "index.html")

    return app

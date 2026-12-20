"""FastAPI application factory: `/v1` API, SSE streams, and the built web UI on one port."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from omni_bi import __version__
from omni_bi.api.deps import require_api_key
from omni_bi.api.routes import (
    approvals,
    datasets,
    decisions,
    documents,
    ingest,
    plugins,
    runs,
    semantic,
    threads,
    workspace,
)
from omni_bi.config import Settings
from omni_bi.harness.runner import RunManager
from omni_bi.services import Services, build_services

WEB_DIST = Path(__file__).resolve().parents[3] / "web" / "dist"


def create_app(settings: Settings | None = None, services: Services | None = None) -> FastAPI:
    settings = settings or (services.settings if services else Settings())

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        svc = services or await build_services(settings)
        app.state.services = svc
        app.state.runs = RunManager(svc)
        await app.state.runs.recover()
        try:
            yield
        finally:
            await app.state.runs.shutdown()
            if services is None:
                await svc.close()

    app = FastAPI(
        title="Omni-BI",
        version=__version__,
        summary="Local-first hybrid BI: ingest, investigate with a bounded LLM harness, visualize, decide.",
        lifespan=lifespan,
    )
    guarded = [Depends(require_api_key)]
    for module in (
        ingest,
        documents,
        datasets,
        threads,
        runs,
        approvals,
        decisions,
        plugins,
        workspace,
        semantic,
    ):
        app.include_router(module.router, prefix="/v1", dependencies=guarded)

    @app.get("/healthz", tags=["system"])
    async def healthz() -> dict[str, str]:
        return {"status": "ok", "version": __version__}

    if WEB_DIST.is_dir():
        app.mount("/assets", StaticFiles(directory=WEB_DIST / "assets"), name="assets")

        @app.get("/{path:path}", include_in_schema=False)
        async def spa(path: str) -> FileResponse:
            candidate = (WEB_DIST / path).resolve()
            if path and candidate.is_file() and candidate.is_relative_to(WEB_DIST):
                return FileResponse(candidate)
            return FileResponse(WEB_DIST / "index.html")

    return app

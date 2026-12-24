"""`POST /v1/ingest` (URL/feed plugins) and `POST /v1/ingest/upload` (dataset or feed files)."""

from __future__ import annotations

import re
from collections.abc import AsyncGenerator
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from starlette.datastructures import UploadFile as MultipartFile
from starlette.formparsers import MultiPartException, MultiPartParser

from omni_bi.acquisition_models import BlockedSource
from omni_bi.api.deps import ServicesDep
from omni_bi.manual_clip import MAX_CLIP_BYTES, ManualClipResponse, attach_manual_clip
from omni_bi.models import IngestRequest, IngestResponse, new_id
from omni_bi.net.egress import EgressError
from omni_bi.project_models import DEFAULT_PROJECT_ID
from omni_bi.security.rbac import require_role
from omni_bi.services import PluginInputError, Services, UnknownPluginError
from omni_bi.store.base import ProjectConflictError

router = APIRouter(tags=["ingest"])
UPLOAD_PLUGINS = {"local_dataset", "rss_news", "docling_parser"}


async def _run(
    services: Services, plugin: str, params: dict[str, object], project_id: str
) -> IngestResponse:
    try:
        return await services.ingest(plugin, params, project_id=project_id)
    except UnknownPluginError as exc:
        raise HTTPException(404, f"unknown ingestor {plugin!r}") from exc
    except PluginInputError as exc:
        raise HTTPException(422, str(exc)) from exc
    except ProjectConflictError:
        raise
    except (EgressError, ValueError) as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/ingest", response_model=IngestResponse, dependencies=[Depends(require_role("analyst"))])
async def ingest(body: IngestRequest, services: ServicesDep) -> IngestResponse:
    """Run an ingestor with JSON params, e.g. `{"plugin":"web_url","params":{"url":"https://..."}}`."""
    if "path" in body.params:
        raise HTTPException(400, "local paths are not accepted over HTTP; use /v1/ingest/upload")
    return await _run(services, body.plugin, body.params, body.project_id)


@router.post("/ingest/upload", response_model=IngestResponse, dependencies=[Depends(require_role("analyst"))])
async def ingest_upload(
    services: ServicesDep,
    file: Annotated[
        UploadFile, File(description="CSV, Parquet, JSON dataset, or RSS/Atom XML feed")
    ],
    plugin: Annotated[str, Form()] = "local_dataset",
    name: Annotated[str | None, Form()] = None,
    project_id: Annotated[str, Form()] = DEFAULT_PROJECT_ID,
) -> IngestResponse:
    if plugin not in UPLOAD_PLUGINS:
        raise HTTPException(400, f"uploads support: {', '.join(sorted(UPLOAD_PLUGINS))}")
    await services.require_project(project_id, active=True)
    original = file.filename or "upload"
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", original)[-120:]
    target = services.settings.upload_dir / f"{new_id('up')}_{safe}"
    max_bytes = services.settings.upload_max_bytes
    size = 0
    with target.open("wb") as out:
        while chunk := await file.read(1 << 20):
            size += len(chunk)
            if size > max_bytes:
                out.close()
                target.unlink(missing_ok=True)
                raise HTTPException(413, f"file exceeds {max_bytes} bytes")
            out.write(chunk)
    params: dict[str, object] = {"path": str(target)}
    if plugin in {"local_dataset", "docling_parser"}:
        params["original_filename"] = original
    if plugin == "local_dataset" and name:
        params["name"] = name
    return await _run(services, plugin, params, project_id)


class ClipTooLarge(MultiPartException):
    pass


async def _bounded_clip(request: Request, limit: int) -> AsyncGenerator[bytes]:
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > limit:
            raise ClipTooLarge("manual clip exceeds the upload size limit")
        yield chunk


@router.get("/projects/{project_id}/blocked-sources", response_model=list[BlockedSource])
async def blocked_sources(project_id: str, services: ServicesDep) -> list[BlockedSource]:
    await services.require_project(project_id)
    return await services.store.list_blocked_sources(project_id)


@router.post(
    "/projects/{project_id}/manual-clip",
    response_model=ManualClipResponse,
    dependencies=[Depends(require_role("analyst"))],
)
async def manual_clip(
    project_id: str, request: Request, services: ServicesDep
) -> ManualClipResponse:
    return await receive_manual_clip(project_id, request, services)


async def receive_manual_clip(
    project_id: str, request: Request, services: Services, *, blocked_id: str | None = None
) -> ManualClipResponse:
    await services.require_project(project_id, active=True)
    if request.headers.get("content-type", "").split(";")[0].lower() != "multipart/form-data":
        raise HTTPException(415, "manual clips require multipart/form-data")
    limit = min(services.settings.upload_max_bytes, MAX_CLIP_BYTES)
    try:
        form = await MultiPartParser(
            request.headers,
            _bounded_clip(request, limit + 16_384),
            max_files=1,
            max_fields=2,
            max_part_size=limit + 16_384,
        ).parse()
    except ClipTooLarge as exc:
        raise HTTPException(413, exc.message) from exc
    except MultiPartException as exc:
        raise HTTPException(422, exc.message) from exc
    try:
        names = [name for name, _ in form.multi_items()]
        additional = {"blocked_source_id"} if blocked_id is None else set()
        if len(names) != len(additional) + 1 or set(names) not in (
            additional | {"html"},
            additional | {"file"},
        ):
            detail = "provide exactly one of html or file"
            if blocked_id is None:
                detail += " and a blocked_source_id"
            raise HTTPException(422, detail)
        source_id = form.get("blocked_source_id") if blocked_id is None else blocked_id
        markup, file = form.get("html"), form.get("file")
        if not isinstance(source_id, str) or not 1 <= len(source_id) <= 80:
            raise HTTPException(422, "provide a valid blocked_source_id")
        if isinstance(markup, str):
            raw = markup.encode()
        elif isinstance(file, MultipartFile):
            raw = await file.read(limit + 1)
        else:
            raise HTTPException(422, "provide a pasted HTML string or an uploaded file")
        if len(raw) > limit:
            raise HTTPException(413, "manual clip exceeds the upload size limit")
    finally:
        await form.close()
    try:
        result = await attach_manual_clip(
            services.context(project_id=project_id), source_id, raw, pasted=isinstance(markup, str)
        )
    except ProjectConflictError:
        raise
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    await services.maybe_auto_name_project(project_id, seed=result.document.title)
    return result

"""`POST /v1/ingest` (URL/feed plugins) and `POST /v1/ingest/upload` (dataset or feed files)."""

from __future__ import annotations

import re
from typing import Annotated

from fastapi import APIRouter, File, Form, HTTPException, UploadFile

from omni_bi.api.deps import ServicesDep
from omni_bi.models import IngestRequest, IngestResponse, new_id
from omni_bi.net.egress import EgressError
from omni_bi.services import PluginInputError, Services, UnknownPluginError

router = APIRouter(tags=["ingest"])
UPLOAD_PLUGINS = {"local_dataset", "rss_news"}


async def _run(services: Services, plugin: str, params: dict[str, object]) -> IngestResponse:
    try:
        return await services.ingest(plugin, params)
    except UnknownPluginError as exc:
        raise HTTPException(404, f"unknown ingestor {plugin!r}") from exc
    except PluginInputError as exc:
        raise HTTPException(422, str(exc)) from exc
    except (EgressError, ValueError) as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/ingest", response_model=IngestResponse)
async def ingest(body: IngestRequest, services: ServicesDep) -> IngestResponse:
    """Run an ingestor with JSON params, e.g. `{"plugin":"web_url","params":{"url":"https://..."}}`."""
    if "path" in body.params:
        raise HTTPException(400, "local paths are not accepted over HTTP; use /v1/ingest/upload")
    return await _run(services, body.plugin, body.params)


@router.post("/ingest/upload", response_model=IngestResponse)
async def ingest_upload(
    services: ServicesDep,
    file: Annotated[
        UploadFile, File(description="CSV, Parquet, JSON dataset, or RSS/Atom XML feed")
    ],
    plugin: Annotated[str, Form()] = "local_dataset",
    name: Annotated[str | None, Form()] = None,
) -> IngestResponse:
    if plugin not in UPLOAD_PLUGINS:
        raise HTTPException(400, f"uploads support: {', '.join(sorted(UPLOAD_PLUGINS))}")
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
    if plugin == "local_dataset":
        params["original_filename"] = original
        if name:
            params["name"] = name
    return await _run(services, plugin, params)

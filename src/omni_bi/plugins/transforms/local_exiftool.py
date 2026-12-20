"""Read allowlisted image metadata from a project-linked Document blob, offline."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import shutil
import subprocess
from io import BytesIO
from pathlib import Path
from typing import TYPE_CHECKING

from PIL import Image
from pydantic import BaseModel

from omni_bi.investigation_models import CanonicalEntity, EntitySchema, RawSnapshot, TransformResult
from omni_bi.plugins.protocols import PluginContext
from omni_bi.plugins.transforms._evidence import Evidence, StrictInput, rows

if TYPE_CHECKING:
    from omni_bi.config import Settings

_SOURCE = "Local ExifTool"
_IMAGE_FORMATS = ["JPEG", "PNG", "TIFF", "WEBP"]
_TAGS = {
    "ImageWidth": "image_width",
    "ImageHeight": "image_height",
    "Make": "camera_make",
    "Model": "camera_model",
    "LensModel": "lens_model",
    "Orientation": "image_orientation",
    "DateTimeOriginal": "embedded_capture_time",
}
_MAX_BYTES = 20_000_000
_MAX_OUTPUT_BYTES = 262_144
_TIMEOUT_SECONDS = 10


class LocalExiftoolInput(StrictInput):
    """Select the source via the entity; no path or tag overrides."""


class LocalExiftoolTransform:
    name = "local_exiftool"
    description = "Read EXIF metadata from a locally stored, project-linked image."
    input_schemas: tuple[EntitySchema, ...] = ("Media", "Document")
    cache_ttl_seconds = 86_400
    version = "1"
    uses_web = False
    InputSchema: type[BaseModel] = LocalExiftoolInput

    def availability(self, settings: Settings) -> str | None:
        return (
            None if shutil.which("exiftool") else "Install ExifTool to read local image metadata."
        )

    async def run(
        self, ctx: PluginContext, entity: CanonicalEntity, params: LocalExiftoolInput
    ) -> TransformResult:
        evidence = Evidence(ctx)
        executable = shutil.which("exiftool")
        if executable is None:
            evidence.note("Install ExifTool to read local image metadata.")
            return evidence.result
        document = (
            await ctx.store.get_document(entity.source_document_id, project_id=ctx.project_id)
            if entity.source_document_id
            else None
        )
        digest = document.metadata.get("raw_blob") if document is not None else None
        if (
            document is None
            or not isinstance(digest, str)
            or not re.fullmatch(r"[a-f0-9]{64}", digest)
        ):
            evidence.note("The selected entity needs a project-linked Document with an image blob.")
            return evidence.result
        try:
            raw, mime = await asyncio.to_thread(
                _read_image,
                ctx.blobs.path_for(digest),
                digest,
                min(ctx.settings.upload_max_bytes, _MAX_BYTES),
            )
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
            evidence.note("The linked image blob is missing, invalid, or exceeds the size limit.")
            return evidence.result
        snapshot = evidence.add_snapshot(
            RawSnapshot(sha256=digest, url=f"document:{document.id}", status=200, mime=mime)
        )
        try:
            tags = await asyncio.to_thread(_read_metadata, executable, raw)
        except (OSError, subprocess.SubprocessError, ValueError, RecursionError):
            evidence.mark_failure()
            evidence.note("ExifTool could not read metadata from the linked image.")
            return evidence.result
        for tag, value in tags.items():
            if prop := _TAGS.get(tag.rsplit(":", 1)[-1]):
                evidence.statement(
                    entity.id, prop, value, _SOURCE, snapshot, confidence=75, external=False
                )
        return evidence.result


def _read_image(path: Path, digest: str, max_bytes: int) -> tuple[bytes, str]:
    with path.open("rb") as stream:
        raw = stream.read(max_bytes + 1)
    if len(raw) > max_bytes or hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("invalid image blob")
    with Image.open(BytesIO(raw), formats=_IMAGE_FORMATS) as image:
        mime = Image.MIME.get(image.format or "")
        if mime is None or image.width * image.height > 25_000_000:
            raise ValueError("unsupported image")
        return raw, mime


def _read_metadata(executable: str, raw: bytes) -> dict[str, str | int | float]:
    # stdin is a bounded copy; neither the content-addressed file nor its path reaches ExifTool.
    result = subprocess.run(
        [executable, "-config", "", "-a", "-G1", "-s", "-json", *[f"-{tag}" for tag in _TAGS], "-"],
        input=raw,
        capture_output=True,
        check=True,
        timeout=_TIMEOUT_SECONDS,
    )
    if len(result.stdout) > _MAX_OUTPUT_BYTES:
        raise ValueError("ExifTool output exceeded the size limit")
    return next(rows(json.loads(result.stdout)), {})


PLUGINS = [LocalExiftoolTransform()]

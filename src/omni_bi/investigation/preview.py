"""Generate a small, re-encoded thumbnail from verified project evidence."""

from io import BytesIO
from pathlib import Path

from PIL import Image, ImageOps

MAX_IMAGE_BYTES = 10_000_000


def image_thumbnail(path: Path) -> bytes:
    with path.open("rb") as source:
        raw = source.read(MAX_IMAGE_BYTES + 1)
    if len(raw) > MAX_IMAGE_BYTES:
        raise ValueError("image exceeds the preview byte limit")
    with Image.open(BytesIO(raw), formats=["JPEG", "PNG", "WEBP", "TIFF"]) as image:
        if image.width * image.height > 25_000_000:
            raise ValueError("image exceeds the preview pixel limit")
        result = BytesIO()
        preview = ImageOps.exif_transpose(image)
        preview.thumbnail((320, 200))
        clean = Image.new("RGB", preview.size, "white")
        clean.paste(preview.convert("RGB"))
        clean.save(result, format="PNG")
        return result.getvalue()

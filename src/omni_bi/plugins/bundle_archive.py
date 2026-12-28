"""Archive hygiene, deterministic `.tar.gz` packing, and blob storage for plugin bundles."""

from __future__ import annotations

import gzip
import hashlib
import io
import os
import posixpath
import re
import stat
import tarfile
import tempfile
import zipfile
from pathlib import Path

from omni_bi.plugins.skill_models import BundleValidationError
from omni_bi.store.base import BlobStore
from omni_bi.store.s3_blob_store import S3BlobStore

_SLUG_RE = re.compile(r"[^a-z0-9-]+")
_HEX64 = frozenset("0123456789abcdef")
_PLUGIN_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
_MAX_FILES = 1_000


def slugify_id(raw: str, *, fallback: str = "plugin") -> str:
    cleaned = _SLUG_RE.sub("-", raw.strip().lower()).strip("-")
    cleaned = re.sub(r"-{2,}", "-", cleaned)[:64].strip("-")
    if not cleaned or not cleaned[0].isalnum():
        return fallback
    return cleaned


def validate_plugin_id(plugin_id: str) -> str:
    if not _PLUGIN_ID_RE.match(plugin_id):
        raise BundleValidationError(f"invalid plugin_id: {plugin_id!r}")
    return plugin_id


def validate_sha256(digest: str) -> str:
    clean = digest.strip().lower()
    if len(clean) != 64 or not set(clean) <= _HEX64:
        raise BundleValidationError("invalid bundle_sha256")
    return clean


def normalize_rel_path(raw_name: str) -> str:
    """Validate an archive member path against traversal, absolute paths, and null bytes."""
    if "\x00" in raw_name or "\\" in raw_name:
        raise BundleValidationError(f"unsafe archive path: {raw_name!r}")
    if raw_name.startswith("/") or re.match(r"^[A-Za-z]:", raw_name):
        raise BundleValidationError(f"absolute path not allowed in bundle: {raw_name!r}")
    if raw_name.endswith("/"):
        return ""
    norm = posixpath.normpath(raw_name)
    parts = norm.split("/")
    if not norm or norm == "." or ".." in parts or parts[0] == "":
        raise BundleValidationError(f"path traversal not allowed in bundle: {raw_name!r}")
    return norm


def _strip_common_root(files: dict[str, tuple[bytes, bool]]) -> dict[str, tuple[bytes, bool]]:
    """Strip a single wrapping folder (standard GitHub archive layout) unless manifest is top-level."""
    if ".claude-plugin/plugin.json" in files or "SKILL.md" in files or not files:
        return files
    top_dirs = {p.split("/", 1)[0] for p in files}
    if len(top_dirs) != 1 or any("/" not in p for p in files):
        return files
    prefix = f"{next(iter(top_dirs))}/"
    return {p.removeprefix(prefix): val for p, val in files.items()}


def _read_bounded_stream(stream: object, max_extracted_bytes: int, running_total: int) -> tuple[bytes, int]:
    buf = bytearray()
    while True:
        chunk = stream.read(65_536)  # type: ignore[attr-defined]
        if not chunk:
            break
        running_total += len(chunk)
        if running_total > max_extracted_bytes:
            raise BundleValidationError(
                f"extracted bundle exceeds {max_extracted_bytes} bytes (zip bomb guard)"
            )
        buf.extend(chunk)
    return bytes(buf), running_total


def extract_archive_bytes(
    data: bytes,
    *,
    max_bundle_bytes: int = 50_000_000,
    max_extracted_bytes: int = 150_000_000,
) -> dict[str, tuple[bytes, bool]]:
    """Safely read a `.zip` or `.tar.gz`/`.tgz` bundle into `{rel_path: (bytes, is_exec)}`."""
    if not data:
        raise BundleValidationError("bundle archive is empty")
    if len(data) > max_bundle_bytes:
        raise BundleValidationError(
            f"bundle exceeds max size ({len(data)} > {max_bundle_bytes} bytes)"
        )

    files: dict[str, tuple[bytes, bool]] = {}
    total = 0

    if zipfile.is_zipfile(io.BytesIO(data)):
        try:
            with zipfile.ZipFile(io.BytesIO(data), "r") as zf:
                infos = zf.infolist()
                if len(infos) > _MAX_FILES:
                    raise BundleValidationError(f"bundle contains too many entries (>{_MAX_FILES})")
                for info in infos:
                    if info.is_dir():
                        continue
                    mode = (info.external_attr >> 16) & 0o170000
                    if mode == stat.S_IFLNK:
                        raise BundleValidationError(
                            f"symlinks are forbidden in bundle: {info.filename}"
                        )
                    if mode not in (0, stat.S_IFREG):
                        raise BundleValidationError(
                            f"special file forbidden in bundle: {info.filename}"
                        )
                    rel = normalize_rel_path(info.filename)
                    if not rel or rel.startswith("__MACOSX/"):
                        continue
                    is_exec = bool((info.external_attr >> 16) & 0o111)
                    with zf.open(info, "r") as fh:
                        content, total = _read_bounded_stream(fh, max_extracted_bytes, total)
                    files[rel] = (content, is_exec)
        except zipfile.BadZipFile as exc:
            raise BundleValidationError(f"corrupt zip archive: {exc}") from exc
    else:
        try:
            with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as tf:
                members = tf.getmembers()
                if len(members) > _MAX_FILES:
                    raise BundleValidationError(f"bundle contains too many entries (>{_MAX_FILES})")
                for member in members:
                    if member.isdir():
                        continue
                    if member.issym() or member.islnk() or not member.isfile():
                        raise BundleValidationError(
                            f"non-regular entry or symlink forbidden in bundle: {member.name}"
                        )
                    rel = normalize_rel_path(member.name)
                    if not rel:
                        continue
                    stream = tf.extractfile(member)
                    if stream is None:
                        continue
                    content, total = _read_bounded_stream(stream, max_extracted_bytes, total)
                    files[rel] = (content, bool(member.mode & 0o111))
        except (tarfile.TarError, OSError) as exc:
            raise BundleValidationError(f"unsupported or corrupt archive: {exc}") from exc

    return _strip_common_root(files)


def build_deterministic_tarball(files: dict[str, tuple[bytes, bool]]) -> tuple[bytes, str]:
    """Pack validated files into a reproducible `.tar.gz` and return `(tar_bytes, sha256)`."""
    raw = io.BytesIO()
    with (
        gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as gz,
        tarfile.open(fileobj=gz, mode="w", format=tarfile.USTAR_FORMAT) as tf,
    ):
        for rel in sorted(files):
            content, is_exec = files[rel]
            info = tarfile.TarInfo(name=rel)
            info.size = len(content)
            info.mtime = 0
            info.uid = 0
            info.gid = 0
            info.uname = ""
            info.gname = ""
            info.mode = 0o755 if is_exec else 0o644
            tf.addfile(info, io.BytesIO(content))
    tar_bytes = raw.getvalue()
    return tar_bytes, hashlib.sha256(tar_bytes).hexdigest()


def bundle_object_key(plugin_id: str, bundle_sha256: str) -> str:
    return f"plugins/{validate_plugin_id(plugin_id)}/{validate_sha256(bundle_sha256)}.tar.gz"


def _local_bundle_path(blobs: BlobStore, plugin_id: str, bundle_sha256: str) -> Path:
    root = getattr(blobs, "root", None)
    if not isinstance(root, Path):
        raise BundleValidationError("unsupported BlobStore backend for plugin bundles")
    return (
        root.parent
        / "plugin_bundles"
        / validate_plugin_id(plugin_id)
        / f"{validate_sha256(bundle_sha256)}.tar.gz"
    )


def store_plugin_bundle(
    blobs: BlobStore, plugin_id: str, bundle_sha256: str, tarball_bytes: bytes
) -> str:
    actual = hashlib.sha256(tarball_bytes).hexdigest()
    if actual != validate_sha256(bundle_sha256):
        raise BundleValidationError("tarball SHA-256 mismatch before persistence")
    if isinstance(blobs, S3BlobStore):
        return blobs.put_object_bytes(
            bundle_object_key(plugin_id, bundle_sha256),
            tarball_bytes,
            content_type="application/gzip",
        )
    target = _local_bundle_path(blobs, plugin_id, bundle_sha256)
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists():
        fd, tmp_name = tempfile.mkstemp(dir=target.parent, suffix=".bundle.tmp")
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(tarball_bytes)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_name, target)
        except BaseException:
            Path(tmp_name).unlink(missing_ok=True)
            raise
    return str(target)


def load_plugin_bundle(blobs: BlobStore, plugin_id: str, bundle_sha256: str) -> bytes:
    expected = validate_sha256(bundle_sha256)
    if isinstance(blobs, S3BlobStore):
        data = blobs.get_object_bytes(bundle_object_key(plugin_id, expected))
    else:
        path = _local_bundle_path(blobs, plugin_id, expected)
        if not path.is_file():
            raise FileNotFoundError(f"bundle not found: {plugin_id}@{expected}")
        data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != expected:
        raise BundleValidationError(
            f"stored bundle integrity check failed for {plugin_id}@{expected}"
        )
    return data

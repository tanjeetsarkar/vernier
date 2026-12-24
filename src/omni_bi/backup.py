"""Atomic self-hosted backup (SQLite online backup + WAL + Silver + Bronze -> `.tar.zst`) & restore."""

from __future__ import annotations

import contextlib
import hashlib
import io
import os
import shutil
import sqlite3
import tarfile
import tempfile
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

import zstandard as zstd
from pydantic import BaseModel, Field

from omni_bi import __version__

MANIFEST_NAME = "manifest.json"
INCLUDED_DIRS = ("silver", "blobs", "exports")
EXCLUDED_SUFFIXES = ("-wal", "-shm", "-journal")


class BackupFileEntry(BaseModel):
    path: str
    size: int
    sha256: str


class BackupManifest(BaseModel):
    version: str = __version__
    created_at: str
    files: list[BackupFileEntry] = Field(default_factory=list)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _snapshot_sqlite(source_db: Path, dest_db: Path) -> None:
    """Create a consistent SQLite snapshot using the Online Backup API (safe during WAL writes)."""
    dest_db.parent.mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect(str(source_db), timeout=30.0)
    dst = sqlite3.connect(str(dest_db))
    try:
        with contextlib.suppress(sqlite3.OperationalError):
            src.execute("PRAGMA wal_checkpoint(PASSIVE)")
        src.backup(dst)
    finally:
        dst.close()
        src.close()


def create_backup(data_dir: Path, out_dir: Path) -> Path:
    """Atomically archive SQLite DB, Silver Parquet, Bronze blobs, and exports to `.tar.zst`."""
    data_dir = data_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    archive_path = out_dir / f"vernier-backup-{ts}.tar.zst"
    tmp_archive = out_dir / f".{archive_path.name}.tmp"

    with tempfile.TemporaryDirectory(prefix="vernier-backup-") as stage_raw:
        stage = Path(stage_raw)
        entries: list[BackupFileEntry] = []

        source_db = data_dir / "omni.db"
        if source_db.is_file():
            dest_db = stage / "omni.db"
            _snapshot_sqlite(source_db, dest_db)
            entries.append(
                BackupFileEntry(
                    path="omni.db",
                    size=dest_db.stat().st_size,
                    sha256=_sha256_file(dest_db),
                )
            )

        for dirname in INCLUDED_DIRS:
            src_dir = data_dir / dirname
            if not src_dir.is_dir():
                continue
            for item in sorted(src_dir.rglob("*")):
                if not item.is_file() or item.name.endswith(EXCLUDED_SUFFIXES):
                    continue
                rel = item.relative_to(data_dir).as_posix()
                target = stage / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(item, target)
                entries.append(
                    BackupFileEntry(
                        path=rel,
                        size=target.stat().st_size,
                        sha256=_sha256_file(target),
                    )
                )

        manifest = BackupManifest(
            version=__version__,
            created_at=datetime.now(UTC).isoformat(),
            files=entries,
        )
        manifest_bytes = manifest.model_dump_json(indent=2).encode("utf-8")

        compressor = zstd.ZstdCompressor(level=3)
        try:
            with (
                tmp_archive.open("wb") as raw_out,
                compressor.stream_writer(raw_out) as zout,
                tarfile.open(fileobj=zout, mode="w|") as tar,
            ):
                info = tarfile.TarInfo(name=MANIFEST_NAME)
                info.size = len(manifest_bytes)
                tar.addfile(info, io.BytesIO(manifest_bytes))
                for entry in entries:
                    tar.add(stage / entry.path, arcname=entry.path, recursive=False)
            os.replace(tmp_archive, archive_path)
        except BaseException:
            tmp_archive.unlink(missing_ok=True)
            raise

    return archive_path


def _safe_member_path(name: str) -> PurePosixPath:
    rel = PurePosixPath(name)
    if rel.is_absolute() or ".." in rel.parts or not rel.parts:
        raise ValueError(f"unsafe archive member path: {name!r}")
    return rel


def restore_backup(archive_path: Path, data_dir: Path, *, force: bool = False) -> BackupManifest:
    """Verify SHA-256 manifest and safely restore a `.tar.zst` backup into `data_dir`."""
    if not archive_path.is_file():
        raise FileNotFoundError(f"backup archive not found: {archive_path}")
    data_dir = data_dir.resolve()
    if data_dir.exists() and any(data_dir.iterdir()) and not force:
        raise FileExistsError(
            f"target directory {data_dir} is not empty; pass --force to overwrite"
        )

    with tempfile.TemporaryDirectory(prefix="vernier-restore-") as stage_raw:
        stage = Path(stage_raw).resolve()
        decompressor = zstd.ZstdDecompressor()
        with (
            archive_path.open("rb") as raw_in,
            decompressor.stream_reader(raw_in) as zin,
            tarfile.open(fileobj=zin, mode="r|") as tar,
        ):
            for member in tar:
                if member.issym() or member.islnk() or member.isdev():
                    raise ValueError(f"unsafe archive link/device entry: {member.name!r}")
                rel = _safe_member_path(member.name)
                if not member.isfile():
                    continue
                dest = (stage / rel).resolve()
                if not dest.is_relative_to(stage):
                    raise ValueError(f"archive member escapes staging dir: {member.name!r}")
                dest.parent.mkdir(parents=True, exist_ok=True)
                extracted = tar.extractfile(member)
                if extracted is None:
                    continue
                with extracted, dest.open("wb") as out:
                    shutil.copyfileobj(extracted, out)

        manifest_file = stage / MANIFEST_NAME
        if not manifest_file.is_file():
            raise ValueError("backup archive missing manifest.json")
        manifest = BackupManifest.model_validate_json(manifest_file.read_text(encoding="utf-8"))

        # Verify every file's integrity before modifying target data_dir.
        for entry in manifest.files:
            rel = _safe_member_path(entry.path)
            candidate = (stage / rel).resolve()
            if not candidate.is_file() or not candidate.is_relative_to(stage):
                raise ValueError(f"backup missing listed file: {entry.path}")
            actual_hash = _sha256_file(candidate)
            if actual_hash != entry.sha256:
                raise ValueError(
                    f"SHA-256 mismatch for {entry.path}: expected {entry.sha256}, got {actual_hash}"
                )

        data_dir.mkdir(parents=True, exist_ok=True)
        for stale in ("omni.db-wal", "omni.db-shm", "omni.db-journal"):
            (data_dir / stale).unlink(missing_ok=True)
        for entry in manifest.files:
            rel = _safe_member_path(entry.path)
            src = stage / rel
            dst = data_dir / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)

    return manifest

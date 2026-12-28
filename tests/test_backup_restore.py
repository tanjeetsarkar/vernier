"""Milestone 5.3 tests: atomic `omni-bi backup --out` / `omni-bi restore --in` CLI integrity."""

from __future__ import annotations

import io
import sqlite3
import tarfile
from pathlib import Path

import pytest
import zstandard as zstd
from typer.testing import CliRunner

from omni_bi.backup import create_backup, restore_backup
from omni_bi.cli import app


def _seed_data_dir(data_dir: Path) -> None:
    (data_dir / "silver" / "ds_1").mkdir(parents=True)
    (data_dir / "blobs").mkdir(parents=True)
    (data_dir / "exports").mkdir(parents=True)
    db = sqlite3.connect(str(data_dir / "omni.db"))
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT)")
    db.execute("INSERT INTO items VALUES (1, 'alpha'), (2, 'beta')")
    db.commit()
    # Leave connection open? Close cleanly after verifying WAL snapshot works.
    db.close()
    (data_dir / "silver" / "ds_1" / "snap1.parquet").write_bytes(b"PAR1-fake-parquet-payload")
    (data_dir / "blobs" / "abc123").write_bytes(b"raw bronze bytes")
    (data_dir / "exports" / "dec_1.md").write_text("# Report\n", encoding="utf-8")


def test_backup_restore_roundtrip_and_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    src = tmp_path / "src_data"
    out = tmp_path / "backups"
    dst = tmp_path / "restored_data"
    _seed_data_dir(src)

    monkeypatch.setenv("OMNI_DATA_DIR", str(src))
    monkeypatch.setenv("STORE_BACKEND", "sqlite")
    monkeypatch.setenv("BLOB_BACKEND", "local")
    monkeypatch.setenv("BUS_BACKEND", "memory")
    runner = CliRunner()
    res = runner.invoke(app, ["backup", "--out", str(out)])
    assert res.exit_code == 0, res.output
    archives = list(out.glob("vernier-backup-*.tar.zst"))
    assert len(archives) == 1
    archive = archives[0]

    # Restore via CLI into empty dir.
    res_restore = runner.invoke(app, ["restore", "--in", str(archive), "--target", str(dst)])
    assert res_restore.exit_code == 0, res_restore.output
    assert (dst / "silver" / "ds_1" / "snap1.parquet").read_bytes() == b"PAR1-fake-parquet-payload"
    assert (dst / "blobs" / "abc123").read_bytes() == b"raw bronze bytes"
    assert (dst / "exports" / "dec_1.md").read_text(encoding="utf-8") == "# Report\n"

    db = sqlite3.connect(str(dst / "omni.db"))
    rows = db.execute("SELECT id, name FROM items ORDER BY id").fetchall()
    db.close()
    assert rows == [(1, "alpha"), (2, "beta")]

    # Non-empty target without --force must fail.
    refused = runner.invoke(app, ["restore", "--in", str(archive), "--target", str(dst)])
    assert refused.exit_code == 1


def test_restore_rejects_corrupted_sha256_manifest(tmp_path: Path) -> None:
    src = tmp_path / "src_data"
    out = tmp_path / "backups"
    _seed_data_dir(src)
    archive = create_backup(src, out)

    tampered = tmp_path / "tampered.tar.zst"
    dctx = zstd.ZstdDecompressor()
    cctx = zstd.ZstdCompressor()
    with (
        archive.open("rb") as fin,
        dctx.stream_reader(fin) as rin,
        tampered.open("wb") as fout,
        cctx.stream_writer(fout) as wout,
        tarfile.open(fileobj=rin, mode="r|") as tar_in,
        tarfile.open(fileobj=wout, mode="w|") as tar_out,
    ):
        for member in tar_in:
            extracted = tar_in.extractfile(member)
            payload = extracted.read() if extracted is not None else b""
            if member.name == "blobs/abc123":
                payload = b"CORRUPTED"
            info = tarfile.TarInfo(name=member.name)
            info.size = len(payload)
            tar_out.addfile(info, io.BytesIO(payload))

    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        restore_backup(tampered, tmp_path / "dst")


def test_restore_rejects_path_traversal_archive(tmp_path: Path) -> None:
    evil = tmp_path / "evil.tar.zst"
    cctx = zstd.ZstdCompressor()
    with evil.open("wb") as fout, cctx.stream_writer(fout) as wout, tarfile.open(fileobj=wout, mode="w|") as tar:
        data = b"pwned"
        info = tarfile.TarInfo(name="../escape.txt")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))

    with pytest.raises(ValueError, match="unsafe archive member path"):
        restore_backup(evil, tmp_path / "dst")

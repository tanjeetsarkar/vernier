from pathlib import Path

import pytest

from omni_bi.store.blob_store import LocalBlobStore


def test_content_addressed_and_idempotent(tmp_path: Path) -> None:
    blobs = LocalBlobStore(tmp_path / "blobs")
    a = blobs.put_bytes(b"hello")
    src = tmp_path / "f.txt"
    src.write_bytes(b"hello")
    assert blobs.put_file(src) == a
    assert blobs.path_for(a).read_bytes() == b"hello"
    assert len(list((tmp_path / "blobs").iterdir())) == 1


def test_rejects_path_traversal(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        LocalBlobStore(tmp_path).path_for("../../etc/passwd")

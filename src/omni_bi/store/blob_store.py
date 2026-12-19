"""Content-addressed local blob store: `data/blobs/<sha256>`."""

from __future__ import annotations

import hashlib
import os
import shutil
import tempfile
from pathlib import Path

_HEX = frozenset("0123456789abcdef")


class LocalBlobStore:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)

    def path_for(self, blob_hash: str) -> Path:
        if len(blob_hash) != 64 or not set(blob_hash) <= _HEX:
            raise ValueError("invalid blob hash")
        return self.root / blob_hash

    def exists(self, blob_hash: str) -> bool:
        return self.path_for(blob_hash).exists()

    def put_bytes(self, data: bytes) -> str:
        digest = hashlib.sha256(data).hexdigest()
        target = self.path_for(digest)
        if not target.exists():
            self._atomic_write(target, data)
        return digest

    def put_file(self, path: Path) -> str:
        sha = hashlib.sha256()
        with path.open("rb") as fh:
            for block in iter(lambda: fh.read(1 << 20), b""):
                sha.update(block)
        digest = sha.hexdigest()
        target = self.path_for(digest)
        if not target.exists():
            fd, tmp = tempfile.mkstemp(dir=self.root)
            os.close(fd)
            shutil.copyfile(path, tmp)
            os.replace(tmp, target)
        return digest

    def _atomic_write(self, target: Path, data: bytes) -> None:
        fd, tmp = tempfile.mkstemp(dir=self.root)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp, target)

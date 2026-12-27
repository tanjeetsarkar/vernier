"""S3 / MinIO content-addressed blob store with read-through local cache.

Bronze raw artifacts live at `s3://<bucket>/bronze/<sha256>`.
Immutable Silver Parquet snapshots live at `s3://<bucket>/silver/<dataset_id>/<snapshot_id>.parquet`.
`path_for(blob_hash)` returns a local read-through cache file so existing callers and DuckDB's
sandboxed `:memory:` engine (`enable_external_access=false`) remain completely unchanged.
"""

from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

if TYPE_CHECKING:
    from types_boto3_s3.client import S3Client

_HEX = frozenset("0123456789abcdef")
_S3_PREFIX = "s3://"


def is_s3_uri(value: str | Path | None) -> bool:
    """Return True if `value` is an `s3://bucket/key` URI."""
    return isinstance(value, str) and value.startswith(_S3_PREFIX)


def parse_s3_uri(uri: str) -> tuple[str, str]:
    """Split `s3://bucket/key` into `(bucket, key)` rejecting empty or traversal keys."""
    if not uri.startswith(_S3_PREFIX):
        raise ValueError(f"not an s3:// URI: {uri!r}")
    parsed = urlsplit(uri)
    bucket = parsed.netloc
    key = parsed.path.lstrip("/")
    if not bucket or not key or ".." in key.split("/"):
        raise ValueError(f"invalid s3:// URI: {uri!r}")
    return bucket, key


def silver_object_key(dataset_id: str, snapshot_id: str) -> str:
    """Canonical S3 object key for an immutable Silver Parquet snapshot."""
    return f"silver/{dataset_id}/{snapshot_id}.parquet"


def _validate_hash(blob_hash: str) -> str:
    if len(blob_hash) != 64 or not set(blob_hash) <= _HEX:
        raise ValueError("invalid blob hash")
    return blob_hash


def _sha256_file(path: Path) -> str:
    sha = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            sha.update(block)
    return sha.hexdigest()


class S3BlobStore:
    """Content-addressed object store over S3 / MinIO compatible with `BlobStore`."""

    def __init__(
        self,
        *,
        bucket: str,
        cache_dir: Path,
        endpoint_url: str | None = None,
        access_key: str | None = None,
        secret_key: str | None = None,
        region: str = "us-east-1",
        use_path_style: bool = True,
        auto_create_bucket: bool = True,
        client: S3Client | None = None,
    ) -> None:
        if not bucket.strip():
            raise ValueError("s3_bucket must not be empty")
        self.bucket = bucket.strip()
        self.cache_dir = cache_dir.resolve()
        self._blob_cache = self.cache_dir / "blobs"
        self._blob_cache.mkdir(parents=True, exist_ok=True)
        self.endpoint_url = endpoint_url
        if client is not None:
            self._client: S3Client = client
        else:
            kwargs: dict[str, Any] = {
                "service_name": "s3",
                "region_name": region,
                "config": Config(
                    s3={"addressing_style": "path" if use_path_style else "virtual"},
                    retries={"max_attempts": 3, "mode": "standard"},
                ),
            }
            if endpoint_url:
                kwargs["endpoint_url"] = endpoint_url
            if access_key is not None:
                kwargs["aws_access_key_id"] = access_key
            if secret_key is not None:
                kwargs["aws_secret_access_key"] = secret_key
            self._client = boto3.client(**kwargs)  # pyright: ignore[reportUnknownMemberType]
        if auto_create_bucket:
            self.ensure_bucket()

    def ensure_bucket(self) -> None:
        """Create the configured bucket if it does not already exist."""
        try:
            self._client.head_bucket(Bucket=self.bucket)
        except ClientError as exc:
            code = str(exc.response.get("Error", {}).get("Code", ""))
            if code in {"404", "NoSuchBucket", "NotFound"}:
                self._client.create_bucket(Bucket=self.bucket)
            else:
                raise

    def _bronze_key(self, blob_hash: str) -> str:
        return f"bronze/{_validate_hash(blob_hash)}"

    def s3_uri(self, key: str) -> str:
        clean = key.lstrip("/")
        if not clean or ".." in clean.split("/"):
            raise ValueError(f"invalid object key: {key!r}")
        return f"s3://{self.bucket}/{clean}"

    def object_exists(self, key: str) -> bool:
        try:
            self._client.head_object(Bucket=self.bucket, Key=key.lstrip("/"))
            return True
        except ClientError as exc:
            code = str(exc.response.get("Error", {}).get("Code", ""))
            if code in {"404", "NoSuchKey", "NotFound"}:
                return False
            raise

    def put_object_bytes(
        self, key: str, data: bytes, *, content_type: str = "application/octet-stream"
    ) -> str:
        clean = key.lstrip("/")
        if not clean or ".." in clean.split("/"):
            raise ValueError(f"invalid object key: {key!r}")
        self._client.put_object(
            Bucket=self.bucket, Key=clean, Body=data, ContentType=content_type
        )
        return self.s3_uri(clean)

    def put_object_file(
        self, key: str, path: Path, *, content_type: str = "application/octet-stream"
    ) -> str:
        clean = key.lstrip("/")
        if not clean or ".." in clean.split("/"):
            raise ValueError(f"invalid object key: {key!r}")
        self._client.upload_file(
            str(path),
            self.bucket,
            clean,
            ExtraArgs={"ContentType": content_type},
        )
        return self.s3_uri(clean)

    def get_object_bytes(self, key: str) -> bytes:
        clean = key.lstrip("/")
        response = self._client.get_object(Bucket=self.bucket, Key=clean)
        return response["Body"].read()

    def get_object_to_path(self, key: str, target: Path, *, bucket: str | None = None) -> Path:
        """Atomically download `s3://<bucket>/<key>` to `target` unless already cached."""
        clean = key.lstrip("/")
        if not clean or ".." in clean.split("/"):
            raise ValueError(f"invalid object key: {key!r}")
        resolved = target.resolve()
        if resolved.exists():
            return resolved
        resolved.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(dir=resolved.parent, suffix=".download.tmp")
        os.close(fd)
        tmp_path = Path(tmp_name)
        try:
            self._client.download_file(bucket or self.bucket, clean, str(tmp_path))
            with tmp_path.open("rb") as fh:
                os.fsync(fh.fileno())
            os.replace(tmp_path, resolved)
        except BaseException:
            tmp_path.unlink(missing_ok=True)
            raise
        return resolved

    def exists(self, blob_hash: str) -> bool:
        return self.object_exists(self._bronze_key(blob_hash))

    def put_bytes(self, data: bytes) -> str:
        digest = hashlib.sha256(data).hexdigest()
        key = self._bronze_key(digest)
        if not self.object_exists(key):
            self.put_object_bytes(key, data)
        cached = self._blob_cache / digest
        if not cached.exists():
            self._atomic_write(cached, data)
        return digest

    def put_file(self, path: Path) -> str:
        digest = _sha256_file(path)
        key = self._bronze_key(digest)
        if not self.object_exists(key):
            self.put_object_file(key, path)
        return digest

    def path_for(self, blob_hash: str) -> Path:
        digest = _validate_hash(blob_hash)
        target = self._blob_cache / digest
        if not target.exists():
            self.get_object_to_path(self._bronze_key(digest), target)
        return target

    def _atomic_write(self, target: Path, data: bytes) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(dir=target.parent, suffix=".blob.tmp")
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_name, target)
        except BaseException:
            Path(tmp_name).unlink(missing_ok=True)
            raise

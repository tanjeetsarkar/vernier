"""FastAPI HTTP server for the zero-secret Warm Sandbox Pool (`vernier-sandbox`)."""

from __future__ import annotations

import asyncio
import hashlib
import io
import os
import posixpath
import re
import shutil
import stat
import tarfile
import time
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException, Request, Response

from vernier_contracts.sandbox import (
    SandboxBundleInfo,
    SandboxExecRequest,
    SandboxExecResponse,
    SandboxHealthResponse,
)
from vernier_sandbox import __version__
from vernier_sandbox.executor import execute_in_sandbox

_PLUGIN_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
_HEX64 = frozenset("0123456789abcdef")
_MAX_TARBALL_BYTES = 50_000_000
_MAX_EXTRACTED_BYTES = 150_000_000


def _validate_bundle_ids(plugin_id: str, bundle_sha256: str) -> tuple[str, str]:
    if not _PLUGIN_ID_RE.match(plugin_id):
        raise HTTPException(400, f"invalid plugin_id: {plugin_id!r}")
    sha = bundle_sha256.strip().lower()
    if len(sha) != 64 or not set(sha) <= _HEX64:
        raise HTTPException(400, "invalid bundle_sha256")
    return plugin_id, sha


def _make_writable_tree(root: Path) -> None:
    if not root.exists():
        return
    for dirpath, dirnames, filenames in os.walk(root):
        os.chmod(dirpath, 0o700)
        for name in filenames:
            p = Path(dirpath) / name
            if not p.is_symlink():
                os.chmod(p, 0o600)
        for name in dirnames:
            os.chmod(Path(dirpath) / name, 0o700)


def _make_readonly_tree(root: Path) -> None:
    for dirpath, _dirnames, filenames in os.walk(root):
        for name in filenames:
            p = Path(dirpath) / name
            if not p.is_symlink():
                cur = p.stat().st_mode
                os.chmod(p, 0o555 if (cur & stat.S_IXUSR) else 0o444)
        os.chmod(dirpath, 0o555)


def _safe_extract_tarball(tar_bytes: bytes, dest: Path) -> None:
    total = 0
    dest.mkdir(parents=True, exist_ok=True)
    resolved_dest = dest.resolve()
    with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:gz") as tf:
        for member in tf.getmembers():
            if member.isdir():
                continue
            if member.issym() or member.islnk() or not member.isfile():
                raise HTTPException(400, f"forbidden tar entry: {member.name}")
            if "\x00" in member.name or "\\" in member.name or member.name.startswith("/"):
                raise HTTPException(400, f"unsafe tar entry path: {member.name}")
            norm = posixpath.normpath(member.name)
            if not norm or norm == "." or ".." in norm.split("/"):
                raise HTTPException(400, f"path traversal in tar entry: {member.name}")
            target = (dest / norm).resolve()
            if not target.is_relative_to(resolved_dest):
                raise HTTPException(400, f"tar entry escapes bundle root: {member.name}")
            stream = tf.extractfile(member)
            if stream is None:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("wb") as out:
                while True:
                    chunk = stream.read(65_536)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > _MAX_EXTRACTED_BYTES:
                        raise HTTPException(400, "extracted bundle exceeds sandbox limit")
                    out.write(chunk)
            os.chmod(target, 0o755 if (member.mode & 0o111) else 0o644)


class SandboxState:
    """Ephemeral concurrency slot pool + read-only refcounted LRU bundle cache."""

    def __init__(
        self,
        *,
        plugins_dir: Path,
        workspace_dir: Path,
        max_slots: int = 4,
        max_memory_mb: int = 384,
        max_cache_mb: int = 384,
    ) -> None:
        self.plugins_dir = plugins_dir.resolve()
        self.workspace_dir = workspace_dir.resolve()
        self.plugins_dir.mkdir(parents=True, exist_ok=True)
        self.workspace_dir.mkdir(parents=True, exist_ok=True)
        self.max_slots = max(1, max_slots)
        self.max_memory_mb = max_memory_mb
        self.max_cache_bytes = max(32, max_cache_mb) * 1024 * 1024
        self._sem = asyncio.Semaphore(self.max_slots)
        self.active_slots = 0
        self._bundle_lru: dict[tuple[str, str], float] = {}
        self._in_use: dict[tuple[str, str], int] = {}
        self._bundle_lock = asyncio.Lock()
        self._scan_existing_bundles()

    def _scan_existing_bundles(self) -> None:
        """Hydrate LRU index from bundles already staged on disk across restarts."""
        if not self.plugins_dir.is_dir():
            return
        for plugin_dir in sorted(self.plugins_dir.iterdir()):
            if not plugin_dir.is_dir() or not _PLUGIN_ID_RE.match(plugin_dir.name):
                continue
            for sha_dir in sorted(plugin_dir.iterdir()):
                if not sha_dir.is_dir():
                    continue
                sha = sha_dir.name.lower()
                if len(sha) == 64 and set(sha) <= _HEX64:
                    self._bundle_lru[(plugin_dir.name, sha)] = sha_dir.stat().st_mtime

    def bundle_path(self, plugin_id: str, bundle_sha256: str) -> Path:
        return self.plugins_dir / plugin_id / bundle_sha256

    def is_cached(self, plugin_id: str, bundle_sha256: str) -> bool:
        path = self.bundle_path(plugin_id, bundle_sha256)
        if path.is_dir():
            self._bundle_lru[(plugin_id, bundle_sha256)] = time.monotonic()
            return True
        self._bundle_lru.pop((plugin_id, bundle_sha256), None)
        return False

    def _dir_size(self, root: Path) -> int:
        total = 0
        for p in root.rglob("*"):
            if p.is_file() and not p.is_symlink():
                total += p.stat().st_size
        return total

    def _evict_if_needed(self) -> None:
        total = self._dir_size(self.plugins_dir)
        if total <= self.max_cache_bytes:
            return
        for key, _ts in sorted(self._bundle_lru.items(), key=lambda item: item[1]):
            if total <= self.max_cache_bytes:
                break
            if self._in_use.get(key, 0) > 0:
                continue
            path = self.bundle_path(key[0], key[1])
            if path.is_dir():
                size = self._dir_size(path)
                _make_writable_tree(path)
                shutil.rmtree(path, ignore_errors=True)
                total -= size
            self._bundle_lru.pop(key, None)

    async def stage_bundle(self, plugin_id: str, bundle_sha256: str, tar_bytes: bytes) -> Path:
        if not tar_bytes or len(tar_bytes) > _MAX_TARBALL_BYTES:
            raise HTTPException(400, "invalid bundle tarball size")
        actual = hashlib.sha256(tar_bytes).hexdigest()
        if actual != bundle_sha256:
            raise HTTPException(
                400, f"bundle SHA-256 mismatch (expected {bundle_sha256}, got {actual})"
            )
        async with self._bundle_lock:
            final = self.bundle_path(plugin_id, bundle_sha256)
            if final.is_dir():
                self._bundle_lru[(plugin_id, bundle_sha256)] = time.monotonic()
                return final
            parent = final.parent
            parent.mkdir(parents=True, exist_ok=True)
            staging = parent / f".staging_{bundle_sha256}_{os.getpid()}_{time.monotonic_ns()}"
            try:
                _safe_extract_tarball(tar_bytes, staging)
                _make_readonly_tree(staging)
                os.replace(staging, final)
            except BaseException:
                if staging.exists():
                    _make_writable_tree(staging)
                    shutil.rmtree(staging, ignore_errors=True)
                raise
            self._bundle_lru[(plugin_id, bundle_sha256)] = time.monotonic()
            self._evict_if_needed()
            return final

    async def exec(self, req: SandboxExecRequest) -> SandboxExecResponse:
        pid, sha = _validate_bundle_ids(req.plugin_id, req.bundle_sha256)
        key = (pid, sha)
        plugin_root = self.bundle_path(pid, sha)
        async with self._bundle_lock:
            if not plugin_root.is_dir():
                raise HTTPException(404, "bundle_not_cached")
            self._bundle_lru[key] = time.monotonic()
            self._in_use[key] = self._in_use.get(key, 0) + 1
        try:
            try:
                await asyncio.wait_for(self._sem.acquire(), timeout=10.0)
            except TimeoutError as exc:
                raise HTTPException(429, "sandbox pool saturated") from exc
            self.active_slots += 1
            try:
                return await execute_in_sandbox(
                    req,
                    plugin_root=plugin_root,
                    workspace_base=self.workspace_dir,
                    plugins_dir=self.plugins_dir,
                    max_memory_mb=self.max_memory_mb,
                )
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from exc
            finally:
                self.active_slots -= 1
                self._sem.release()
        finally:
            async with self._bundle_lock:
                remaining = self._in_use.get(key, 1) - 1
                if remaining <= 0:
                    self._in_use.pop(key, None)
                else:
                    self._in_use[key] = remaining


def create_sandbox_app(
    *,
    plugins_dir: Path | None = None,
    workspace_dir: Path | None = None,
    max_slots: int | None = None,
    max_memory_mb: int | None = None,
    max_cache_mb: int | None = None,
) -> FastAPI:
    state = SandboxState(
        plugins_dir=plugins_dir or Path(os.environ.get("SANDBOX_PLUGINS_DIR", "/plugins")),
        workspace_dir=workspace_dir or Path(os.environ.get("SANDBOX_WORKSPACE_DIR", "/workspace")),
        max_slots=max_slots or int(os.environ.get("SANDBOX_MAX_SLOTS", "4")),
        max_memory_mb=max_memory_mb or int(os.environ.get("SANDBOX_MAX_MEMORY_MB", "384")),
        max_cache_mb=max_cache_mb or int(os.environ.get("SANDBOX_MAX_CACHE_MB", "384")),
    )
    app = FastAPI(title="vernier-sandbox", version=__version__)
    app.state.sandbox = state

    @app.get("/healthz", response_model=SandboxHealthResponse)
    async def healthz() -> SandboxHealthResponse:
        return SandboxHealthResponse(
            status="ok",
            active_slots=state.active_slots,
            max_slots=state.max_slots,
            cached_bundles=len(state._bundle_lru),
        )

    @app.get("/readyz")
    async def readyz() -> dict[str, str]:
        if not state.plugins_dir.is_dir() or not state.workspace_dir.is_dir():
            raise HTTPException(503, "sandbox mounts unavailable")
        return {"status": "ready"}

    @app.head("/bundles/{plugin_id}/{bundle_sha256}")
    async def head_bundle(plugin_id: str, bundle_sha256: str) -> Response:
        pid, sha = _validate_bundle_ids(plugin_id, bundle_sha256)
        return Response(status_code=200 if state.is_cached(pid, sha) else 404)

    @app.put("/bundles/{plugin_id}/{bundle_sha256}", response_model=SandboxBundleInfo)
    async def put_bundle(
        plugin_id: str, bundle_sha256: str, request: Request
    ) -> SandboxBundleInfo:
        pid, sha = _validate_bundle_ids(plugin_id, bundle_sha256)
        body = await request.body()
        root = await state.stage_bundle(pid, sha, body)
        return SandboxBundleInfo(
            plugin_id=pid, bundle_sha256=sha, cached=True, extracted_root=str(root)
        )

    @app.post("/exec", response_model=SandboxExecResponse)
    async def exec_command(req: SandboxExecRequest) -> SandboxExecResponse:
        return await state.exec(req)

    return app


def main() -> None:
    host = os.environ.get("SANDBOX_HOST", "0.0.0.0")
    port = int(os.environ.get("SANDBOX_PORT", "8090"))
    uvicorn.run(create_sandbox_app(), host=host, port=port)


if __name__ == "__main__":
    main()

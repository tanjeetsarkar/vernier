"""HTTP client for `vernier-sandbox` plus path-jailed Claude Code alias command builder."""

from __future__ import annotations

import posixpath
from collections.abc import Awaitable, Callable
from typing import Any

import httpx

from vernier_contracts.sandbox import SandboxExecRequest, SandboxExecResponse

SANDBOX_PLUGINS_ROOT = "/plugins"


def plugin_root_for(plugin_id: str, bundle_sha256: str) -> str:
    return f"{SANDBOX_PLUGINS_ROOT}/{plugin_id}/{bundle_sha256}"


def skill_dir_for(plugin_id: str, bundle_sha256: str, skill_rel_dir: str) -> str:
    root = plugin_root_for(plugin_id, bundle_sha256)
    clean = skill_rel_dir.strip("/")
    return f"{root}/{clean}" if clean else root


def _jail_path(raw_path: str, *, plugin_root: str, allow_plugin_root: bool) -> str:
    """Validate that a sandbox alias target stays inside `/workspace` (or `plugin_root`)."""
    raw = raw_path.strip()
    if not raw or "\x00" in raw or "\\" in raw:
        raise ValueError(f"unsafe path: {raw_path!r}")
    if raw.startswith("${CLAUDE_PLUGIN_ROOT}"):
        if not allow_plugin_root:
            raise ValueError("write access to plugin root is forbidden")
        raw = plugin_root + raw.removeprefix("${CLAUDE_PLUGIN_ROOT}")
    if raw.startswith("/"):
        norm = posixpath.normpath(raw)
        if norm == "/workspace" or norm.startswith("/workspace/"):
            return norm
        if allow_plugin_root and (norm == plugin_root or norm.startswith(f"{plugin_root}/")):
            return norm
        raise ValueError(f"path escapes sandbox jail: {raw_path!r}")
    norm_rel = posixpath.normpath(raw)
    if norm_rel == "." or not norm_rel:
        return "/workspace"
    if ".." in norm_rel.split("/"):
        raise ValueError(f"path traversal rejected: {raw_path!r}")
    return f"/workspace/{norm_rel}"


def build_alias_command(
    tool_name: str,
    args: dict[str, Any],
    *,
    plugin_root: str,
) -> list[str] | None:
    """Build a path-jailed command for Claude Code sandbox tool aliases."""
    if tool_name == "Bash":
        cmd = str(args.get("command") or "").strip()
        return ["bash", "-c", cmd] if cmd else None
    if tool_name == "Read":
        raw = str(args.get("file_path") or args.get("path") or "").strip()
        if not raw:
            return None
        path = _jail_path(raw, plugin_root=plugin_root, allow_plugin_root=True)
        return ["cat", "--", path]
    if tool_name == "Write":
        raw = str(args.get("file_path") or args.get("path") or "").strip()
        if not raw:
            return None
        path = _jail_path(raw, plugin_root=plugin_root, allow_plugin_root=False)
        content = str(args.get("content") or "")
        return [
            "python3",
            "-c",
            "import pathlib,sys; p=pathlib.Path(sys.argv[1]); "
            "p.parent.mkdir(parents=True,exist_ok=True); p.write_text(sys.argv[2])",
            path,
            content,
        ]
    if tool_name == "Edit":
        raw = str(args.get("file_path") or args.get("path") or "").strip()
        old = str(args.get("old_string") or "")
        new = str(args.get("new_string") or "")
        if not raw or not old:
            return None
        path = _jail_path(raw, plugin_root=plugin_root, allow_plugin_root=False)
        return [
            "python3",
            "-c",
            "import pathlib,sys; p=pathlib.Path(sys.argv[1]); t=p.read_text(); "
            "p.write_text(t.replace(sys.argv[2],sys.argv[3],1))",
            path,
            old,
            new,
        ]
    if tool_name == "Grep":
        pattern = str(args.get("pattern") or "").strip()
        if not pattern:
            return None
        raw = str(args.get("path") or "/workspace").strip()
        path = _jail_path(raw, plugin_root=plugin_root, allow_plugin_root=True)
        return ["grep", "-rn", "--", pattern, path]
    if tool_name == "Glob":
        pattern = str(args.get("pattern") or "*").strip()
        raw = str(args.get("path") or "/workspace").strip()
        path = _jail_path(raw, plugin_root=plugin_root, allow_plugin_root=True)
        return ["find", path, "-name", pattern]
    return None


class SandboxClient:
    """Async HTTP client targeting `vernier-sandbox` (zero secrets, internal network only)."""

    def __init__(
        self,
        *,
        base_url: str,
        timeout_seconds: float = 35.0,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = float(timeout_seconds)
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(
            base_url=self.base_url, timeout=self.timeout_seconds
        )

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def has_bundle(self, plugin_id: str, bundle_sha256: str) -> bool:
        resp = await self._client.head(f"/bundles/{plugin_id}/{bundle_sha256}")
        return resp.status_code == 200

    async def upload_bundle(self, plugin_id: str, bundle_sha256: str, tar_bytes: bytes) -> None:
        resp = await self._client.put(
            f"/bundles/{plugin_id}/{bundle_sha256}",
            content=tar_bytes,
            headers={"Content-Type": "application/gzip"},
            timeout=60.0,
        )
        if resp.status_code >= 400:
            raise RuntimeError(f"sandbox bundle upload failed ({resp.status_code}): {resp.text[:300]}")

    async def ensure_bundle_staged(
        self,
        plugin_id: str,
        bundle_sha256: str,
        fetch_bundle: Callable[[str, str], Awaitable[bytes]],
    ) -> None:
        if await self.has_bundle(plugin_id, bundle_sha256):
            return
        tar_bytes = await fetch_bundle(plugin_id, bundle_sha256)
        await self.upload_bundle(plugin_id, bundle_sha256, tar_bytes)

    async def exec(
        self,
        req: SandboxExecRequest,
        *,
        timeout_seconds: float | None = None,
    ) -> SandboxExecResponse:
        cap = int(max(1.0, float(timeout_seconds if timeout_seconds is not None else self.timeout_seconds)))
        effective_timeout = min(int(req.timeout_seconds), cap)
        payload = req.model_copy(update={"timeout_seconds": effective_timeout})
        resp = await self._client.post(
            "/exec",
            json=payload.model_dump(mode="json"),
            timeout=float(effective_timeout + 10),
        )
        if resp.status_code >= 400:
            raise RuntimeError(f"sandbox exec failed ({resp.status_code}): {resp.text[:300]}")
        return SandboxExecResponse.model_validate(resp.json())

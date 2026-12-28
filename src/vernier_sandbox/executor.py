"""Resource-capped subprocess executor for `vernier-sandbox`."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import os
import posixpath
import re
import resource
import shutil
import signal
import time
import uuid
from contextlib import suppress
from pathlib import Path

from vernier_contracts.sandbox import (
    SandboxExecRequest,
    SandboxExecResponse,
    SandboxOutputFile,
)

_SECRET_ENV_PARTS = (
    "KEY",
    "TOKEN",
    "SECRET",
    "PASSWORD",
    "CREDENTIAL",
    "AUTH",
    "DATABASE",
    "REDIS",
    "AWS_",
    "S3_",
    "OMNI_",
    "LLM_",
    "INTERNAL_",
)
_SAFE_ENV_KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
_WORKSPACE_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9_.-])/workspace(?=/|$|\s|['\"])")
_MAX_OUTPUT_FILE_BYTES = 10_000_000
_MAX_OUTPUT_FILES = 20
_SAFE_PATH = "/usr/local/bin:/usr/bin:/bin"


def _validate_rel_subpath(raw: str) -> str:
    if not raw:
        return ""
    if "\x00" in raw or "\\" in raw or raw.startswith("/"):
        raise ValueError(f"unsafe relative path: {raw!r}")
    norm = posixpath.normpath(raw)
    if norm == ".":
        return ""
    if ".." in norm.split("/"):
        raise ValueError(f"path traversal rejected: {raw!r}")
    return norm


def build_clean_env(
    *,
    plugin_root: Path,
    skill_dir: Path,
    workspace: Path,
    env_allowlist: dict[str, str],
) -> dict[str, str]:
    """Construct a minimal zero-secret environment rejecting any secret-like variable names."""
    env: dict[str, str] = {
        "PATH": _SAFE_PATH,
        "HOME": str(workspace),
        "WORKSPACE_DIR": str(workspace),
        "TMPDIR": str(workspace / "tmp"),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONUNBUFFERED": "1",
        "LANG": "C.UTF-8",
        "CLAUDE_PLUGIN_ROOT": str(plugin_root),
        "CLAUDE_SKILL_DIR": str(skill_dir),
    }
    for k, v in env_allowlist.items():
        uk = k.strip().upper()
        if not _SAFE_ENV_KEY_RE.match(uk):
            continue
        if any(part in uk for part in _SECRET_ENV_PARTS):
            continue
        env[uk] = str(v)[:1024]
    return env


def resolve_command(
    command: list[str], *, plugin_root: Path, skill_dir: Path, workspace: Path
) -> list[str]:
    if not command:
        raise ValueError("command must not be empty")
    ws_str = str(workspace)
    resolved: list[str] = []
    for token in command:
        if "\x00" in token:
            raise ValueError("null byte in command argument")
        expanded = token.replace("${CLAUDE_SKILL_DIR}", str(skill_dir)).replace(
            "${CLAUDE_PLUGIN_ROOT}", str(plugin_root)
        )
        expanded = _WORKSPACE_TOKEN_RE.sub(lambda _m: ws_str, expanded)
        resolved.append(expanded)
    return resolved


def _apply_limits(*, timeout_seconds: int, max_memory_mb: int, is_node: bool) -> None:
    """Apply POSIX rlimits in child process before exec (hardened inside container cgroup)."""
    cpu = max(1, timeout_seconds)
    resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu + 1))
    resource.setrlimit(resource.RLIMIT_FSIZE, (25 * 1024 * 1024, 25 * 1024 * 1024))
    resource.setrlimit(resource.RLIMIT_NOFILE, (64, 64))
    with suppress(ValueError, OSError):
        resource.setrlimit(resource.RLIMIT_NPROC, (32, 32))
    # V8/Node reserves large virtual address space; rely on container mem_limit for Node.
    if not is_node and max_memory_mb > 0:
        mem_bytes = max_memory_mb * 1024 * 1024
        with suppress(ValueError, OSError):
            resource.setrlimit(resource.RLIMIT_AS, (mem_bytes, mem_bytes))


async def _read_bounded(stream: asyncio.StreamReader | None, max_bytes: int) -> tuple[bytes, bool]:
    if stream is None:
        return b"", False
    buf = bytearray()
    truncated = False
    while True:
        chunk = await stream.read(16_384)
        if not chunk:
            break
        remaining = max_bytes - len(buf)
        if remaining > 0:
            buf.extend(chunk[:remaining])
        if len(chunk) > remaining:
            truncated = True
    return bytes(buf), truncated


def _write_inline_files(workspace: Path, req: SandboxExecRequest) -> None:
    resolved_ws = workspace.resolve()
    for ref in req.inline_files:
        rel = _validate_rel_subpath(ref.path)
        if not rel:
            continue
        target = (workspace / rel).resolve()
        if not target.is_relative_to(resolved_ws):
            raise ValueError(f"inline file escapes workspace: {ref.path!r}")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(base64.b64decode(ref.content_b64, validate=True))


def _collect_outputs(workspace: Path, *, include_b64: bool) -> list[SandboxOutputFile]:
    out_dir = workspace / "out"
    if not out_dir.is_dir():
        return []
    resolved_out = out_dir.resolve()
    outputs: list[SandboxOutputFile] = []
    for path in sorted(out_dir.rglob("*")):
        if len(outputs) >= _MAX_OUTPUT_FILES:
            break
        if path.is_symlink() or not path.is_file():
            continue
        resolved = path.resolve()
        if not resolved.is_relative_to(resolved_out):
            continue
        if resolved.stat().st_size > _MAX_OUTPUT_FILE_BYTES:
            continue
        data = resolved.read_bytes()
        rel = str(resolved.relative_to(resolved_out))
        outputs.append(
            SandboxOutputFile(
                path=rel,
                s3_key="",
                sha256=hashlib.sha256(data).hexdigest(),
                content_b64=base64.b64encode(data).decode("ascii") if include_b64 else None,
            )
        )
    return outputs


def _prepare_slot(
    req: SandboxExecRequest,
    plugin_root: Path,
    workspace_base: Path,
    plugins_dir: Path | None,
) -> tuple[Path, list[str], dict[str, str]]:
    resolved_plugin = plugin_root.resolve()
    if plugins_dir is not None and not resolved_plugin.is_relative_to(plugins_dir.resolve()):
        raise ValueError("plugin_root escapes plugins directory")
    rel_dir = _validate_rel_subpath(req.skill_rel_dir)
    skill_dir = (resolved_plugin / rel_dir).resolve() if rel_dir else resolved_plugin
    if not skill_dir.is_relative_to(resolved_plugin):
        raise ValueError("skill_rel_dir escapes plugin root")

    slot_dir = (workspace_base / f"slot_{uuid.uuid4().hex[:16]}").resolve()
    slot_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(slot_dir, 0o700)
    (slot_dir / "tmp").mkdir(parents=True, exist_ok=True, mode=0o700)
    (slot_dir / "out").mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        _write_inline_files(slot_dir, req)
        cmd = resolve_command(
            req.command, plugin_root=resolved_plugin, skill_dir=skill_dir, workspace=slot_dir
        )
        env = build_clean_env(
            plugin_root=resolved_plugin,
            skill_dir=skill_dir,
            workspace=slot_dir,
            env_allowlist=req.env_allowlist,
        )
        return slot_dir, cmd, env
    except BaseException:
        shutil.rmtree(slot_dir, ignore_errors=True)
        raise


def _kill_group(pid: int) -> None:
    with suppress(ProcessLookupError, PermissionError):
        os.killpg(pid, signal.SIGKILL)


async def execute_in_sandbox(
    req: SandboxExecRequest,
    *,
    plugin_root: Path,
    workspace_base: Path,
    plugins_dir: Path | None = None,
    max_memory_mb: int = 384,
) -> SandboxExecResponse:
    """Execute one Tier B command inside an ephemeral `0o700` workspace with strict isolation."""
    slot_dir, cmd, env = await asyncio.to_thread(
        _prepare_slot, req, plugin_root, workspace_base, plugins_dir
    )
    started = time.monotonic()
    proc: asyncio.subprocess.Process | None = None
    stdout_task: asyncio.Task[tuple[bytes, bool]] | None = None
    stderr_task: asyncio.Task[tuple[bytes, bool]] | None = None
    try:
        exe_name = posixpath.basename(cmd[0]).lower()
        is_node = exe_name in ("node", "nodejs")

        def _preexec() -> None:
            _apply_limits(
                timeout_seconds=req.timeout_seconds,
                max_memory_mb=max_memory_mb,
                is_node=is_node,
            )

        proc = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=str(slot_dir),
            env=env,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
            preexec_fn=_preexec,
        )
        per_stream_cap = max(512, req.max_output_bytes)
        timed_out = False
        stdout_task = asyncio.create_task(_read_bounded(proc.stdout, per_stream_cap))
        stderr_task = asyncio.create_task(_read_bounded(proc.stderr, per_stream_cap))
        try:
            await asyncio.wait_for(proc.wait(), timeout=req.timeout_seconds)
            (stdout_b, out_trunc), (stderr_b, err_trunc) = await asyncio.gather(
                stdout_task, stderr_task
            )
        except TimeoutError:
            timed_out = True
            _kill_group(proc.pid)
            stdout_task.cancel()
            stderr_task.cancel()
            await asyncio.gather(stdout_task, stderr_task, return_exceptions=True)
            with suppress(asyncio.CancelledError, Exception):
                await asyncio.wait_for(proc.wait(), timeout=2.0)
            stdout_b, out_trunc = b"", False
            stderr_b = f"sandbox execution timed out after {req.timeout_seconds}s".encode()
            err_trunc = False

        exit_code = -9 if timed_out else int(proc.returncode or 0)
        outputs = _collect_outputs(slot_dir, include_b64=req.return_output_files)
        return SandboxExecResponse(
            exit_code=exit_code,
            stdout=stdout_b.decode("utf-8", errors="replace"),
            stderr=stderr_b.decode("utf-8", errors="replace"),
            output_files=outputs,
            duration_ms=int((time.monotonic() - started) * 1000),
            truncated=out_trunc or err_trunc,
        )
    finally:
        if proc is not None:
            _kill_group(proc.pid)
        for task in (stdout_task, stderr_task):
            if task is not None and not task.done():
                task.cancel()
        if stdout_task is not None or stderr_task is not None:
            pending = [t for t in (stdout_task, stderr_task) if t is not None and not t.done()]
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
        shutil.rmtree(slot_dir, ignore_errors=True)

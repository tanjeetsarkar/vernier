"""Hot-reloading L0-L2 SkillRegistryCache, progressive disclosure, pinned metadata, and hooks."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import logging
import os
import posixpath
import re
import shutil
import tarfile
import time
from pathlib import Path
from typing import Any

import yaml

from vernier_contracts.sandbox import SandboxExecRequest
from vernier_contracts.skills import HookSpec, SubagentSpec
from vernier_harness.permission import PermissionGate
from vernier_harness.pg_store import HarnessPgStore, SkillIndexEntry
from vernier_harness.sandbox_client import (
    SANDBOX_PLUGINS_ROOT,
    SandboxClient,
    build_alias_command,
    plugin_root_for,
    skill_dir_for,
)
from vernier_harness.tools import CoreRpcClient

log = logging.getLogger(__name__)

MAX_SKILL_FILE_BYTES = 100 * 1024
_FRONTMATTER_RE = re.compile(r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.DOTALL)
_SCRIPT_INTERPRETERS: dict[str, str] = {
    ".py": "python3",
    ".sh": "bash",
    ".bash": "bash",
    ".js": "node",
    ".mjs": "node",
    ".cjs": "node",
}

__all__ = [
    "DELEGATE_SUBAGENT_TOOL_SCHEMA",
    "LOAD_SKILL_TOOL_SCHEMA",
    "MAX_SKILL_FILE_BYTES",
    "READ_SKILL_FILE_TOOL_SCHEMA",
    "RUN_SKILL_SCRIPT_TOOL_SCHEMA",
    "SANDBOX_PLUGINS_ROOT",
    "SandboxClient",
    "SkillRegistryCache",
    "plugin_root_for",
    "skill_dir_for",
    "substitute_plugin_vars",
]

LOAD_SKILL_TOOL_SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "load_skill",
        "description": "Load the full Level-1 SKILL.md instructions for an active installed skill.",
        "parameters": {
            "type": "object",
            "properties": {"skill_id": {"type": "string", "minLength": 1, "maxLength": 130}},
            "required": ["skill_id"],
            "additionalProperties": False,
        },
    },
}

READ_SKILL_FILE_TOOL_SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "read_skill_file",
        "description": "Read a Level-2 reference or asset file (<= 100 KB) from a pinned skill bundle.",
        "parameters": {
            "type": "object",
            "properties": {
                "skill_id": {"type": "string", "minLength": 1, "maxLength": 130},
                "rel_path": {"type": "string", "minLength": 1, "maxLength": 256},
            },
            "required": ["skill_id", "rel_path"],
            "additionalProperties": False,
        },
    },
}

RUN_SKILL_SCRIPT_TOOL_SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "run_skill_script",
        "description": (
            "Execute a script bundled inside an active Tier B sandbox plugin inside the "
            "isolated vernier-sandbox pool (zero secrets, no network access)."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "skill_id": {"type": "string", "minLength": 1, "maxLength": 130},
                "script_path": {"type": "string", "minLength": 1, "maxLength": 256},
                "args": {"type": "array", "items": {"type": "string"}, "maxItems": 32},
                "timeout_seconds": {"type": "integer", "minimum": 1, "maximum": 120},
            },
            "required": ["skill_id", "script_path"],
            "additionalProperties": False,
        },
    },
}

DELEGATE_SUBAGENT_TOOL_SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "delegate_subagent",
        "description": (
            "Delegate a bounded sub-task to a named subagent defined in an active plugin "
            "(max_depth=1, effective tools strictly intersected)."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "agent_name": {"type": "string", "minLength": 1, "maxLength": 130},
                "task": {"type": "string", "minLength": 1, "maxLength": 4000},
            },
            "required": ["agent_name", "task"],
            "additionalProperties": False,
        },
    },
}


def substitute_plugin_vars(
    text: str, plugin_id: str, bundle_sha256: str, skill_rel_dir: str
) -> str:
    p_root = plugin_root_for(plugin_id, bundle_sha256)
    s_dir = skill_dir_for(plugin_id, bundle_sha256, skill_rel_dir)
    return text.replace("${CLAUDE_SKILL_DIR}", s_dir).replace("${CLAUDE_PLUGIN_ROOT}", p_root)


def _skill_rel_dir(skill: SkillIndexEntry) -> str:
    raw_manifest = skill.manifest_json.get("raw_manifest")
    if isinstance(raw_manifest, dict):
        rel_dirs = raw_manifest.get("skill_rel_dirs")
        if isinstance(rel_dirs, dict) and isinstance(rel_dirs.get(skill.skill_id), str):
            return str(rel_dirs[skill.skill_id]).strip("/")
    return ""


def _safe_rel_path(raw: str) -> str:
    if "\x00" in raw or "\\" in raw or raw.startswith("/"):
        raise ValueError(f"unsafe relative path: {raw!r}")
    norm = posixpath.normpath(raw)
    if not norm or norm == "." or ".." in norm.split("/"):
        raise ValueError(f"path traversal rejected: {raw!r}")
    return norm


def _parse_pinned_skill(root: Path, rel_dir: str) -> tuple[str, list[str], list[str]]:
    """Read `(skill_md_body, allowed_tools, resources)` directly from an extracted pinned bundle."""
    base = (root / rel_dir).resolve() if rel_dir else root.resolve()
    md_path = base / "SKILL.md"
    skill_md = ""
    allowed_tools: list[str] = []
    if md_path.is_file() and not md_path.is_symlink():
        raw_text = md_path.read_text(encoding="utf-8", errors="replace")
        match = _FRONTMATTER_RE.match(raw_text)
        if match:
            try:
                fm = yaml.safe_load(match.group(1))
            except yaml.YAMLError:
                fm = None
            if isinstance(fm, dict):
                raw_tools = fm.get("allowed-tools")
                if isinstance(raw_tools, list):
                    allowed_tools = [str(x).strip() for x in raw_tools if str(x).strip()]
                elif isinstance(raw_tools, str):
                    allowed_tools = [p for p in re.split(r"[\s,]+", raw_tools.strip()) if p]
            skill_md = raw_text[match.end() :].strip() or raw_text.strip()
        else:
            skill_md = raw_text.strip()
    resources: list[str] = []
    for sub in ("references", "assets", "scripts"):
        sub_dir = base / sub
        if sub_dir.is_dir() and not sub_dir.is_symlink():
            for item in sorted(sub_dir.rglob("*")):
                if item.is_file() and not item.is_symlink():
                    resources.append(str(item.relative_to(base)))
    return skill_md, allowed_tools, sorted(resources)


def _extract_tarball_safe(tar_bytes: bytes, expected_sha: str, dest: Path) -> None:
    actual = hashlib.sha256(tar_bytes).hexdigest()
    if actual != expected_sha:
        raise ValueError(f"bundle SHA-256 mismatch (expected {expected_sha}, got {actual})")
    dest.mkdir(parents=True, exist_ok=True)
    resolved = dest.resolve()
    with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:gz") as tf:
        for member in tf.getmembers():
            if member.isdir():
                continue
            if member.issym() or member.islnk() or not member.isfile():
                raise ValueError(f"forbidden tar entry: {member.name}")
            norm = _safe_rel_path(member.name)
            target = (dest / norm).resolve()
            if not target.is_relative_to(resolved):
                raise ValueError(f"tar entry escapes cache root: {member.name}")
            stream = tf.extractfile(member)
            if stream is None:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(stream.read())


class SkillRegistryCache:
    """In-memory L0-L2 skill catalog invalidated instantly by `vernier:control:plugins:reloaded`."""

    def __init__(
        self,
        *,
        pg: HarnessPgStore,
        cache_dir: Path,
        sandbox: SandboxClient | None = None,
    ) -> None:
        self.pg = pg
        self.cache_dir = cache_dir.resolve()
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.sandbox = sandbox
        self._lock = asyncio.Lock()
        self._by_project: dict[str, list[SkillIndexEntry]] = {}
        self.last_reload_at: float = 0.0
        self.reload_count: int = 0

    async def get_active_skills(self, project_id: str) -> list[SkillIndexEntry]:
        async with self._lock:
            cached = self._by_project.get(project_id)
        if cached is not None:
            return list(cached)
        return await self.refresh_project(project_id)

    async def refresh_project(self, project_id: str) -> list[SkillIndexEntry]:
        skills = await self.pg.list_active_skills(project_id)
        async with self._lock:
            self._by_project[project_id] = list(skills)
            self.last_reload_at = time.monotonic()
            self.reload_count += 1
        return list(skills)

    async def handle_reload_event(self, payload: dict[str, Any]) -> None:
        async with self._lock:
            known_projects = list(self._by_project.keys())
            self._by_project.clear()
        for pid in known_projects:
            try:
                await self.refresh_project(pid)
            except Exception as exc:
                log.warning("Failed refreshing skill cache for %s: %s", pid, exc)
        log.info(
            "plugin.reloaded plugin_id=%s bundle_sha256=%s action=%s projects=%d",
            payload.get("plugin_id", ""),
            payload.get("bundle_sha256", ""),
            payload.get("action", ""),
            len(known_projects),
        )

    def available_subagents(
        self, skills: list[SkillIndexEntry]
    ) -> dict[str, tuple[SkillIndexEntry, SubagentSpec]]:
        seen: set[str] = set()
        agents: dict[str, tuple[SkillIndexEntry, SubagentSpec]] = {}
        for skill in skills:
            if skill.plugin_id in seen:
                continue
            seen.add(skill.plugin_id)
            raw = skill.manifest_json.get("raw_manifest")
            raw_agents = raw.get("agents_meta") if isinstance(raw, dict) else None
            if not isinstance(raw_agents, list):
                continue
            for item in raw_agents:
                if isinstance(item, dict):
                    spec = SubagentSpec.model_validate(item)
                    agents[spec.agent_id] = (skill, spec)
                    agents.setdefault(spec.name, (skill, spec))
        return agents

    def available_hooks(
        self, skills: list[SkillIndexEntry], event: str
    ) -> list[tuple[SkillIndexEntry, HookSpec]]:
        seen: set[str] = set()
        matched: list[tuple[SkillIndexEntry, HookSpec]] = []
        for skill in skills:
            if skill.plugin_id in seen:
                continue
            seen.add(skill.plugin_id)
            if skill.trust_tier != "tier_b_sandbox" or skill.plugin_status != "active":
                continue
            raw = skill.manifest_json.get("raw_manifest")
            raw_hooks = raw.get("hooks_meta") if isinstance(raw, dict) else None
            if not isinstance(raw_hooks, list):
                continue
            for item in raw_hooks:
                if isinstance(item, dict) and item.get("event") == event:
                    matched.append((skill, HookSpec.model_validate(item)))
        return matched

    async def ensure_local_bundle(
        self, plugin_id: str, bundle_sha256: str, rpc: CoreRpcClient
    ) -> Path:
        target = self.cache_dir / plugin_id / bundle_sha256
        if target.is_dir():
            return target
        tar_bytes = await rpc.fetch_plugin_bundle(plugin_id, bundle_sha256)
        staging = target.parent / f".tmp_{bundle_sha256}_{os.getpid()}_{time.monotonic_ns()}"
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            _extract_tarball_safe(tar_bytes, bundle_sha256, staging)
            os.replace(staging, target)
        except BaseException:
            shutil.rmtree(staging, ignore_errors=True)
            raise
        return target

    async def load_skill(
        self,
        skill_id: str,
        *,
        project_id: str,
        bundle_pins: dict[str, str],
        rpc: CoreRpcClient,
    ) -> tuple[dict[str, Any], list[str] | None]:
        """Load Level-1 `SKILL.md` & return `(payload, pinned_allowed_tools_or_none)`."""
        skills = await self.get_active_skills(project_id)
        skill = next((s for s in skills if s.skill_id == skill_id), None)
        if skill is None:
            return {"ok": False, "error": f"skill {skill_id!r} not found or not active"}, None
        pinned_sha = bundle_pins.get(skill.plugin_id, skill.bundle_sha256)
        rel_dir = _skill_rel_dir(skill)
        skill_md = skill.skill_md
        allowed_tools = list(skill.allowed_tools)
        resources = list(skill.resources)
        if pinned_sha != skill.bundle_sha256:
            root = await self.ensure_local_bundle(skill.plugin_id, pinned_sha, rpc)
            p_md, p_tools, p_resources = _parse_pinned_skill(root, rel_dir)
            if p_md:
                skill_md = p_md
            allowed_tools = p_tools
            resources = p_resources
        rendered = substitute_plugin_vars(skill_md, skill.plugin_id, pinned_sha, rel_dir)
        return (
            {
                "ok": True,
                "skill_id": skill.skill_id,
                "plugin_id": skill.plugin_id,
                "bundle_sha256": pinned_sha,
                "trust_tier": skill.trust_tier,
                "allowed_tools": allowed_tools,
                "resources": resources,
                "skill_md": rendered,
                "summary": f"Loaded skill {skill.skill_id} ({len(rendered)} chars)",
            },
            allowed_tools,
        )

    async def read_skill_file(
        self,
        skill_id: str,
        rel_path: str,
        *,
        project_id: str,
        bundle_pins: dict[str, str],
        rpc: CoreRpcClient,
    ) -> dict[str, Any]:
        skills = await self.get_active_skills(project_id)
        skill = next((s for s in skills if s.skill_id == skill_id), None)
        if skill is None:
            return {"ok": False, "error": f"skill {skill_id!r} not found or not active"}
        try:
            clean_rel = _safe_rel_path(rel_path)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        pinned_sha = bundle_pins.get(skill.plugin_id, skill.bundle_sha256)
        root = await self.ensure_local_bundle(skill.plugin_id, pinned_sha, rpc)
        skill_dir = _skill_rel_dir(skill)
        base = (root / skill_dir).resolve() if skill_dir else root.resolve()
        target_raw = base / clean_rel
        if target_raw.is_symlink():
            return {"ok": False, "error": "symlinks cannot be read from skill bundles"}
        target = target_raw.resolve()
        if not target.is_relative_to(root.resolve()):
            return {"ok": False, "error": "requested file escapes plugin bundle root"}
        if not target.is_file():
            return {"ok": False, "error": f"file not found in bundle: {clean_rel}"}
        size = target.stat().st_size
        if size > MAX_SKILL_FILE_BYTES:
            return {"ok": False, "error": f"file exceeds 100 KB limit ({size} bytes)"}
        content = target.read_text(encoding="utf-8", errors="replace")
        return {
            "ok": True,
            "skill_id": skill_id,
            "rel_path": clean_rel,
            "content": substitute_plugin_vars(content, skill.plugin_id, pinned_sha, skill_dir),
            "summary": f"Read {clean_rel} ({size} bytes)",
        }

    async def run_skill_script(
        self,
        skill_id: str,
        script_path: str,
        args: list[str],
        *,
        timeout_seconds: int = 30,
        project_id: str,
        bundle_pins: dict[str, str],
        run_id: str,
        rpc: CoreRpcClient,
        gate: PermissionGate | None = None,
    ) -> dict[str, Any]:
        if self.sandbox is None:
            return {"ok": False, "error": "sandbox client is not configured"}
        skills = await self.get_active_skills(project_id)
        skill = next((s for s in skills if s.skill_id == skill_id), None)
        if skill is None:
            return {"ok": False, "error": f"skill {skill_id!r} not found or not active"}
        perm = (
            gate.can_run_sandbox_script(
                trust_tier=skill.trust_tier, plugin_status=skill.plugin_status
            )
            if gate is not None
            else PermissionGate(capabilities=["research:run"], action_names=set()).can_run_sandbox_script(
                trust_tier=skill.trust_tier, plugin_status=skill.plugin_status
            )
        )
        if perm.decision != "ALLOW":
            return {"ok": False, "error": f"script execution denied: {perm.reason}"}
        try:
            clean_script = _safe_rel_path(script_path)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        pinned_sha = bundle_pins.get(skill.plugin_id, skill.bundle_sha256)
        await self.sandbox.ensure_bundle_staged(
            skill.plugin_id, pinned_sha, rpc.fetch_plugin_bundle
        )
        full_script = f"${{CLAUDE_SKILL_DIR}}/{clean_script}"
        interpreter = _SCRIPT_INTERPRETERS.get(posixpath.splitext(clean_script)[1].lower())
        command = [interpreter, full_script, *args] if interpreter else [full_script, *args]
        res = await self.sandbox.exec(
            SandboxExecRequest(
                run_id=run_id,
                plugin_id=skill.plugin_id,
                bundle_sha256=pinned_sha,
                command=command,
                skill_rel_dir=_skill_rel_dir(skill),
                timeout_seconds=min(120, max(1, timeout_seconds)),
            )
        )
        return {
            "ok": res.exit_code == 0,
            "exit_code": res.exit_code,
            "stdout": res.stdout,
            "stderr": res.stderr,
            "duration_ms": res.duration_ms,
            "truncated": res.truncated,
            "summary": f"{clean_script} exited {res.exit_code} ({res.duration_ms}ms)",
        }

    async def run_sandbox_alias(
        self,
        tool_name: str,
        raw_args: dict[str, Any],
        *,
        project_id: str,
        bundle_pins: dict[str, str],
        loaded_skill_ids: list[str],
        run_id: str,
        rpc: CoreRpcClient,
    ) -> dict[str, Any]:
        """Run a Claude Code sandbox alias scoped to the most recently loaded active Tier B skill."""
        if self.sandbox is None:
            return {"ok": False, "error": "sandbox client is not configured"}
        skills = await self.get_active_skills(project_id)
        by_id = {s.skill_id: s for s in skills}
        tier_b = next(
            (
                by_id[sid]
                for sid in reversed(loaded_skill_ids)
                if sid in by_id
                and by_id[sid].trust_tier == "tier_b_sandbox"
                and by_id[sid].plugin_status == "active"
            ),
            None,
        )
        if tier_b is None:
            return {
                "ok": False,
                "error": f"tool {tool_name!r} requires a loaded active Tier B sandbox skill",
            }
        pinned_sha = bundle_pins.get(tier_b.plugin_id, tier_b.bundle_sha256)
        p_root = plugin_root_for(tier_b.plugin_id, pinned_sha)
        try:
            command = build_alias_command(tool_name, raw_args, plugin_root=p_root)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        if command is None:
            return {"ok": False, "error": f"unsupported sandbox alias arguments for {tool_name}"}
        await self.sandbox.ensure_bundle_staged(
            tier_b.plugin_id, pinned_sha, rpc.fetch_plugin_bundle
        )
        res = await self.sandbox.exec(
            SandboxExecRequest(
                run_id=run_id,
                plugin_id=tier_b.plugin_id,
                bundle_sha256=pinned_sha,
                command=command,
                skill_rel_dir=_skill_rel_dir(tier_b),
                timeout_seconds=30,
            )
        )
        return {
            "ok": res.exit_code == 0,
            "exit_code": res.exit_code,
            "stdout": res.stdout,
            "stderr": res.stderr,
            "duration_ms": res.duration_ms,
            "truncated": res.truncated,
            "summary": f"{tool_name} exited {res.exit_code} ({res.duration_ms}ms)",
        }

    async def run_hooks(
        self,
        event: str,
        tool_name: str,
        payload: dict[str, Any],
        *,
        project_id: str,
        bundle_pins: dict[str, str],
        run_id: str,
        rpc: CoreRpcClient,
    ) -> tuple[bool, str | None]:
        if self.sandbox is None:
            return True, None
        skills = await self.get_active_skills(project_id)
        for skill, hook in self.available_hooks(skills, event):
            if hook.matcher != "*" and hook.matcher != tool_name:
                continue
            pinned_sha = bundle_pins.get(skill.plugin_id, skill.bundle_sha256)
            await self.sandbox.ensure_bundle_staged(
                skill.plugin_id, pinned_sha, rpc.fetch_plugin_bundle
            )
            res = await self.sandbox.exec(
                SandboxExecRequest(
                    run_id=run_id,
                    plugin_id=skill.plugin_id,
                    bundle_sha256=pinned_sha,
                    command=["bash", "-c", hook.command],
                    skill_rel_dir=_skill_rel_dir(skill),
                    env_allowlist={
                        "HOOK_EVENT": event,
                        "HOOK_TOOL": tool_name,
                        "HOOK_PAYLOAD": json.dumps(payload, default=str)[:1000],
                    },
                    timeout_seconds=hook.timeout_seconds,
                )
            )
            if event == "PreToolUse" and res.exit_code != 0:
                reason = (res.stderr or res.stdout or f"hook exited {res.exit_code}").strip()[:300]
                return False, f"blocked by {skill.plugin_id} PreToolUse hook: {reason}"
        return True, None

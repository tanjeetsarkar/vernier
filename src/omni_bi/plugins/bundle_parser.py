"""Manifest, frontmatter, hooks, `.mcp.json`, and Tier A/B/C parsing for plugin bundles."""

from __future__ import annotations

import json
import posixpath
import re
from datetime import UTC, datetime
from typing import Any

import yaml

from omni_bi.net.egress import EgressError, validate_public_url
from omni_bi.plugins.bundle_archive import (
    build_deterministic_tarball,
    extract_archive_bytes,
    slugify_id,
)
from omni_bi.plugins.skill_models import (
    BundleValidationError,
    HookSpec,
    PluginBundleResult,
    PluginManifest,
    PluginRecord,
    PluginSourceType,
    PluginStatus,
    ScopeKind,
    SkillCommandSpec,
    SkillSpec,
    SkillStatus,
    SubagentSpec,
    TrustTier,
)

_EXECUTABLE_EXTS = frozenset({".py", ".sh", ".bash", ".js", ".mjs", ".cjs", ".ts", ".ps1", ".rb"})
_DECLARATIVE_EXTS = frozenset(
    {".md", ".txt", ".json", ".yaml", ".yml", ".csv", ".png", ".jpg", ".jpeg", ".svg", ".webp", ""}
)
_FRONTMATTER_RE = re.compile(r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.DOTALL)
_VALID_HOOK_EVENTS = frozenset({"PreToolUse", "PostToolUse", "Stop", "SessionStart"})


def parse_frontmatter(text: str, *, context: str) -> tuple[dict[str, Any], str]:
    match = _FRONTMATTER_RE.match(text)
    if not match:
        return {}, text
    try:
        parsed = yaml.safe_load(match.group(1))
    except yaml.YAMLError as exc:
        raise BundleValidationError(f"invalid YAML frontmatter in {context}: {exc}") from exc
    if parsed is None:
        return {}, text[match.end() :]
    if not isinstance(parsed, dict):
        raise BundleValidationError(f"YAML frontmatter in {context} must be a mapping")
    return {str(k): v for k, v in parsed.items()}, text[match.end() :]


def _parse_allowed_tools(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, list):
        return [str(item).strip() for item in raw if str(item).strip()]
    if isinstance(raw, str):
        return [p for p in re.split(r"[\s,]+", raw.strip()) if p]
    raise BundleValidationError("allowed-tools must be a list or string")


def _parse_hook_timeout(raw: Any) -> int:
    if raw is None:
        return 15
    try:
        val = int(raw)
    except (TypeError, ValueError) as exc:
        raise BundleValidationError(f"invalid hook timeout in hooks/hooks.json: {raw!r}") from exc
    return min(60, max(1, val))


def _parse_hooks(raw_bytes: bytes) -> list[HookSpec]:
    try:
        raw = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BundleValidationError(f"invalid hooks/hooks.json: {exc}") from exc
    if not isinstance(raw, dict):
        raise BundleValidationError("hooks/hooks.json must be a JSON object")
    hooks: list[HookSpec] = []
    container = raw.get("hooks", raw)
    if isinstance(container, dict):
        for event, entries in container.items():
            if event not in _VALID_HOOK_EVENTS or not isinstance(entries, list):
                continue
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                matcher = str(entry.get("matcher") or "*")
                nested = entry.get("hooks")
                items = nested if isinstance(nested, list) else [entry]
                for item in items:
                    if isinstance(item, dict) and isinstance(item.get("command"), str):
                        cmd = item["command"].strip()[:500]
                        if not cmd:
                            continue
                        hooks.append(
                            HookSpec(
                                event=event,  # type: ignore[arg-type]
                                matcher=matcher,
                                command=cmd,
                                timeout_seconds=_parse_hook_timeout(item.get("timeout")),
                            )
                        )
    elif isinstance(container, list):
        for entry in container:
            if isinstance(entry, dict) and entry.get("event") in _VALID_HOOK_EVENTS:
                normalized = dict(entry)
                if "timeout_seconds" in normalized:
                    normalized["timeout_seconds"] = _parse_hook_timeout(
                        normalized["timeout_seconds"]
                    )
                try:
                    hooks.append(HookSpec.model_validate(normalized))
                except Exception as exc:
                    raise BundleValidationError(f"invalid hook entry: {exc}") from exc
    return hooks


def _parse_mcp_json(raw_bytes: bytes) -> tuple[dict[str, Any], list[str]]:
    try:
        raw = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BundleValidationError(f"invalid .mcp.json: {exc}") from exc
    if not isinstance(raw, dict):
        raise BundleValidationError(".mcp.json must be a JSON object")
    warnings: list[str] = []
    servers = raw.get("mcpServers", raw)
    if isinstance(servers, dict):
        for name, cfg in servers.items():
            if isinstance(cfg, dict) and isinstance(cfg.get("url"), str):
                try:
                    validate_public_url(cfg["url"].strip())
                except EgressError as exc:
                    warnings.append(f"MCP server {name!r} URL flagged by SSRF guard: {exc}")
            elif isinstance(cfg, dict) and cfg.get("command"):
                warnings.append(
                    f"MCP server {name!r} uses stdio command; requires isolated sidecar + admin review"
                )
    return raw, warnings


def _classify_trust_tier(
    files: dict[str, tuple[bytes, bool]], *, has_hooks: bool, has_mcp: bool
) -> tuple[TrustTier, bool]:
    """Return `(trust_tier, has_scripts)` strictly failing upward on executable content."""
    has_scripts = any(
        "scripts" in rel.split("/")
        or is_exec
        or posixpath.splitext(rel)[1].lower() in _EXECUTABLE_EXTS
        for rel, (_body, is_exec) in files.items()
    )
    if has_mcp:
        return "tier_c_mcp", has_scripts
    if has_scripts or has_hooks:
        return "tier_b_sandbox", has_scripts
    if any(posixpath.splitext(rel)[1].lower() not in _DECLARATIVE_EXTS for rel in files):
        return "tier_b_sandbox", True
    return "tier_a_declarative", False


def parse_plugin_bundle(
    archive_bytes: bytes,
    *,
    source_type: PluginSourceType,
    source_uri: str | None = None,
    scope: ScopeKind = "project",
    project_id: str | None = None,
    auto_enable: bool = False,
    allow_auto_activate_tier_a: bool = False,
    max_bundle_bytes: int = 50_000_000,
    max_extracted_bytes: int = 150_000_000,
) -> PluginBundleResult:
    """Parse, validate, classify trust tier, and deterministically repackage a plugin archive."""
    files = extract_archive_bytes(
        archive_bytes,
        max_bundle_bytes=max_bundle_bytes,
        max_extracted_bytes=max_extracted_bytes,
    )
    if not files:
        raise BundleValidationError("bundle contains no files")

    raw_plugin_json: dict[str, Any] = {}
    if ".claude-plugin/plugin.json" in files:
        try:
            parsed = json.loads(files[".claude-plugin/plugin.json"][0].decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise BundleValidationError(f"invalid .claude-plugin/plugin.json: {exc}") from exc
        if not isinstance(parsed, dict):
            raise BundleValidationError(".claude-plugin/plugin.json must be a JSON object")
        raw_plugin_json = parsed

    skill_paths = sorted(
        rel
        for rel in files
        if rel == "SKILL.md" or (rel.startswith("skills/") and rel.endswith("/SKILL.md"))
    )
    if not raw_plugin_json and not skill_paths:
        raise BundleValidationError(
            "bundle must contain .claude-plugin/plugin.json or SKILL.md (or skills/<name>/SKILL.md)"
        )

    derived_name = str(raw_plugin_json.get("name") or "").strip()
    if not derived_name and skill_paths:
        fm, _ = parse_frontmatter(
            files[skill_paths[0]][0].decode("utf-8", errors="replace"), context=skill_paths[0]
        )
        derived_name = str(fm.get("name") or "").strip()
    if not derived_name:
        raise BundleValidationError("missing plugin or skill `name`")

    plugin_id = slugify_id(derived_name)
    display_name = str(raw_plugin_json.get("displayName") or raw_plugin_json.get("name") or derived_name)[:120]
    version = str(raw_plugin_json.get("version") or "1.0.0").strip()[:64] or "1.0.0"
    description = str(raw_plugin_json.get("description") or "").strip()[:1024]

    tarball_bytes, bundle_sha256 = build_deterministic_tarball(files)
    warnings: list[str] = []
    hooks_list = _parse_hooks(files["hooks/hooks.json"][0]) if "hooks/hooks.json" in files else []
    mcp_meta: dict[str, Any] = {}
    has_mcp = ".mcp.json" in files
    if has_mcp:
        mcp_meta, mcp_warnings = _parse_mcp_json(files[".mcp.json"][0])
        warnings.extend(mcp_warnings)

    trust_tier, has_scripts = _classify_trust_tier(
        files, has_hooks=bool(hooks_list), has_mcp=has_mcp
    )
    initial_status: PluginStatus = (
        "active"
        if (trust_tier == "tier_a_declarative" and auto_enable and allow_auto_activate_tier_a)
        else "draft"
    )
    initial_skill_status: SkillStatus = "active" if initial_status == "active" else "draft"

    skills: list[SkillSpec] = []
    skill_rel_dirs: dict[str, str] = {}
    for s_path in skill_paths:
        text = files[s_path][0].decode("utf-8", errors="replace")
        fm, body = parse_frontmatter(text, context=s_path)
        rel_dir = "" if (d := posixpath.dirname(s_path)) == "." else d
        skill_name = slugify_id(
            str(fm.get("name") or (posixpath.basename(rel_dir) if rel_dir else plugin_id)),
            fallback=plugin_id,
        )
        skill_desc = str(fm.get("description") or description or f"Skill {skill_name}").strip()[:1024]
        if not skill_desc:
            raise BundleValidationError(f"skill {s_path} missing description")
        allowed_tools = _parse_allowed_tools(fm.get("allowed-tools"))
        prefix = f"{rel_dir}/" if rel_dir else ""
        resources = sorted(
            rel.removeprefix(prefix)
            for rel in files
            if rel != s_path
            and rel.startswith(prefix)
            and rel.removeprefix(prefix).startswith(("references/", "assets/", "scripts/"))
        )
        skill_id = f"{plugin_id}:{skill_name}"
        skill_rel_dirs[skill_id] = rel_dir
        skills.append(
            SkillSpec(
                skill_id=skill_id,
                plugin_id=plugin_id,
                name=skill_name,
                description=skill_desc,
                version=version,
                bundle_sha256=bundle_sha256,
                allowed_tools=allowed_tools,
                has_scripts=any(r.startswith("scripts/") for r in resources),
                has_hooks=bool(hooks_list),
                origin="installed",
                status=initial_skill_status,
                scope=scope,
                project_id=None if scope == "global" else project_id,
                skill_md=body.strip() or text.strip(),
                resources=resources,
            )
        )

    commands_meta = [
        SkillCommandSpec(
            command_id=f"/{plugin_id}:{slugify_id(posixpath.splitext(posixpath.basename(rel))[0], fallback='cmd')}",
            plugin_id=plugin_id,
            name=slugify_id(posixpath.splitext(posixpath.basename(rel))[0], fallback="cmd"),
            description=str(fm.get("description") or "").strip()[:300],
            argument_hint=str(fm.get("argument-hint") or "").strip()[:120],
            template_md=body.strip(),
        ).model_dump(mode="json")
        for rel in sorted(files)
        if rel.startswith("commands/") and rel.endswith(".md")
        for fm, body in [parse_frontmatter(files[rel][0].decode("utf-8", errors="replace"), context=rel)]
    ]
    agents_meta = [
        SubagentSpec(
            agent_id=f"{plugin_id}:{slugify_id(posixpath.splitext(posixpath.basename(rel))[0], fallback='agent')}",
            plugin_id=plugin_id,
            name=slugify_id(posixpath.splitext(posixpath.basename(rel))[0], fallback="agent"),
            description=str(fm.get("description") or "").strip()[:300],
            allowed_tools=_parse_allowed_tools(fm.get("tools") or fm.get("allowed-tools")),
            system_prompt_md=body.strip(),
        ).model_dump(mode="json")
        for rel in sorted(files)
        if rel.startswith("agents/") and rel.endswith(".md")
        for fm, body in [parse_frontmatter(files[rel][0].decode("utf-8", errors="replace"), context=rel)]
    ]

    now = datetime.now(UTC)
    manifest = PluginManifest(
        plugin_id=plugin_id,
        display_name=display_name,
        version=version,
        description=description,
        source_type=source_type,
        source_uri=source_uri,
        trust_tier=trust_tier,
        skills=[s.skill_id for s in skills],
        commands=[c["command_id"] for c in commands_meta],
        agents=[a["agent_id"] for a in agents_meta],
        has_scripts=has_scripts,
        has_hooks=bool(hooks_list),
        has_mcp=has_mcp,
        raw_manifest={
            "plugin_json": raw_plugin_json,
            "skill_rel_dirs": skill_rel_dirs,
            "commands_meta": commands_meta,
            "agents_meta": agents_meta,
            "hooks_meta": [h.model_dump(mode="json") for h in hooks_list],
            "mcp_meta": mcp_meta,
            "version_history": [],
        },
    )
    record = PluginRecord(
        plugin_id=plugin_id,
        display_name=display_name,
        source_type=source_type,
        source_uri=source_uri,
        active_version=version,
        active_sha256=bundle_sha256,
        trust_tier=trust_tier,
        status=initial_status,
        scope=scope,
        project_id=None if scope == "global" else project_id,
        manifest=manifest,
        created_at=now,
        updated_at=now,
    )
    return PluginBundleResult(
        plugin=record,
        skills=skills,
        tarball_bytes=tarball_bytes,
        bundle_sha256=bundle_sha256,
        warnings=warnings,
    )

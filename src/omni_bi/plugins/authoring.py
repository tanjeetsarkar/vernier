"""Guided Playbook (`SKILL.md`) authoring, zip packaging, and safe dry-run validation."""

from __future__ import annotations

import ast
import io
import posixpath
import re
import zipfile
from typing import Any, Literal

import httpx
import yaml
from pydantic import BaseModel, ConfigDict, Field

from omni_bi.config import Settings
from omni_bi.plugins.bundle_archive import normalize_rel_path, slugify_id
from omni_bi.plugins.bundle_parser import parse_plugin_bundle
from omni_bi.plugins.skill_models import (
    BundleValidationError,
    PluginRecord,
    ScopeKind,
    SkillSpec,
    TrustTier,
)

KNOWN_TOOL_NAMES = frozenset(
    {
        "list_sources",
        "duckdb_sql",
        "doc_search",
        "web_fetch",
        "web_search",
        "lookup_semantic",
        "create_view",
        "record_decision",
        "load_skill",
        # Friendly UI / Claude Code aliases
        "SQL",
        "Read",
        "Write",
        "Edit",
        "Grep",
        "Glob",
        "Bash",
        "WebSearch",
        "WebFetch",
        "Chart",
    }
)
_SAFE_FILENAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


class SkillAuthorRequest(BaseModel):
    """Payload for `POST /v1/skills/author` from the Visual Playbook Builder UI."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=64)
    description: str = Field(min_length=1, max_length=300)
    when_to_use: str = Field(default="", max_length=400)
    instructions: list[str] = Field(default_factory=list, max_length=40)
    allowed_tools: list[str] = Field(default_factory=list, max_length=30)
    raw_skill_md: str | None = Field(default=None, max_length=100_000)
    reference_filename: str | None = Field(default=None, max_length=64)
    reference_content: str | None = Field(default=None, max_length=100_000)
    script_filename: str | None = Field(default=None, max_length=64)
    script_content: str | None = Field(default=None, max_length=100_000)
    scope: ScopeKind = "project"
    project_id: str | None = "prj_default"
    version: str = Field(default="1.0.0", min_length=1, max_length=32)


class SkillAuthorResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    plugin: PluginRecord
    skills: list[SkillSpec]
    bundle_uri: str
    rendered_skill_md: str
    warnings: list[str] = Field(default_factory=list)


class SkillDryRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=64)
    description: str = Field(min_length=1, max_length=300)
    when_to_use: str = Field(default="", max_length=400)
    instructions: list[str] = Field(default_factory=list, max_length=40)
    allowed_tools: list[str] = Field(default_factory=list, max_length=30)
    raw_skill_md: str | None = Field(default=None, max_length=100_000)
    reference_filename: str | None = Field(default=None, max_length=64)
    reference_content: str | None = Field(default=None, max_length=100_000)
    script_filename: str | None = Field(default=None, max_length=64)
    script_content: str | None = Field(default=None, max_length=100_000)


class SkillDryRunResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ok: bool
    slug: str
    trust_tier: TrustTier
    estimated_tokens: int
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    rendered_skill_md: str
    syntax_checked_in: Literal["none", "ast", "sandbox"] = "none"


def render_skill_md(
    *,
    name: str,
    description: str,
    when_to_use: str = "",
    instructions: list[str] | None = None,
    allowed_tools: list[str] | None = None,
    raw_skill_md: str | None = None,
    script_filename: str | None = None,
    reference_filename: str | None = None,
) -> str:
    """Render a strictly `agentskills.io` / Claude Code compliant `SKILL.md`."""
    if raw_skill_md is not None and raw_skill_md.strip():
        return raw_skill_md.strip() + "\n"

    slug = slugify_id(name, fallback="playbook")
    frontmatter: dict[str, Any] = {
        "name": slug,
        "description": " ".join(description.split()).strip(),
    }
    if allowed_tools:
        frontmatter["allowed-tools"] = [t.strip() for t in allowed_tools if t.strip()]
    if when_to_use.strip():
        frontmatter["when-to-use"] = " ".join(when_to_use.split()).strip()

    fm_yaml = yaml.safe_dump(frontmatter, sort_keys=False, allow_unicode=True).strip()
    title = name.strip()
    lines = ["---", fm_yaml, "---", "", f"# {title}", ""]
    if when_to_use.strip():
        lines.extend([f"**When to use:** {when_to_use.strip()}", ""])
    clean_steps = [s.strip() for s in (instructions or []) if s.strip()]
    if clean_steps:
        lines.append("## Procedure")
        lines.append("")
        for idx, step in enumerate(clean_steps, 1):
            lines.append(f"{idx}. {step}")
        lines.append("")
    if reference_filename and reference_filename.strip():
        lines.extend([f"See `references/{reference_filename.strip()}` for supporting details.", ""])
    if script_filename and script_filename.strip():
        lines.extend(
            [
                "## Helper Script",
                "",
                f"Execute `scripts/{script_filename.strip()}` inside the isolated sandbox when needed.",
                "",
            ]
        )
    return "\n".join(lines).rstrip() + "\n"


def _validate_attachment_name(filename: str, *, allowed_exts: frozenset[str], label: str) -> str:
    clean = filename.strip()
    if not _SAFE_FILENAME_RE.match(clean) or ".." in clean or "/" in clean or "\\" in clean:
        raise BundleValidationError(f"invalid {label} filename: {filename!r}")
    ext = posixpath.splitext(clean)[1].lower()
    if ext not in allowed_exts:
        raise BundleValidationError(
            f"{label} filename {filename!r} must use one of: {', '.join(sorted(allowed_exts))}"
        )
    return clean


def build_authored_zip(
    *,
    name: str,
    version: str,
    skill_md: str,
    reference_filename: str | None = None,
    reference_content: str | None = None,
    script_filename: str | None = None,
    script_content: str | None = None,
    description: str = "",
) -> tuple[str, bytes]:
    """Package guided Playbook fields into a clean in-memory `.zip` bundle."""
    slug = slugify_id(name, fallback="playbook")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        plugin_meta = {
            "name": slug,
            "version": version.strip() or "1.0.0",
            "description": description.strip() or f"Playbook {name.strip()}",
        }
        import json

        zf.writestr(normalize_rel_path(f"{slug}/.claude-plugin/plugin.json"), json.dumps(plugin_meta, indent=2))
        zf.writestr(normalize_rel_path(f"{slug}/SKILL.md"), skill_md.encode("utf-8"))
        if reference_filename and reference_content:
            ref_name = _validate_attachment_name(
                reference_filename, allowed_exts=frozenset({".md", ".txt", ".json", ".csv"}), label="reference"
            )
            zf.writestr(normalize_rel_path(f"{slug}/references/{ref_name}"), reference_content.encode("utf-8"))
        if script_filename and script_content is not None and script_content.strip():
            scr_name = _validate_attachment_name(
                script_filename, allowed_exts=frozenset({".py"}), label="script"
            )
            info = zipfile.ZipInfo(normalize_rel_path(f"{slug}/scripts/{scr_name}"))
            info.external_attr = 0o100755 << 16
            zf.writestr(info, script_content.encode("utf-8"))
    return slug, buf.getvalue()


async def _check_python_syntax(
    script_name: str,
    script_content: str,
    settings: Settings,
    *,
    sandbox_transport: httpx.AsyncBaseTransport | None = None,
) -> tuple[bool, str | None, Literal["ast", "sandbox"]]:
    """Validate Tier B Python syntax via `vernier-sandbox` when configured, else pure `ast.parse`."""
    try:
        ast.parse(script_content, filename=script_name)
    except SyntaxError as exc:
        return False, f"Python syntax error in {script_name} line {exc.lineno}: {exc.msg}", "ast"

    if settings.sandbox_url:
        try:
            url = f"{settings.sandbox_url.rstrip('/')}/exec"
            check_code = (
                "import ast, sys; "
                "ast.parse(sys.stdin.read(), filename='script.py'); "
                "print('SYNTAX_OK')"
            )
            async with httpx.AsyncClient(timeout=10.0, transport=sandbox_transport) as client:
                resp = await client.post(
                    url,
                    json={
                        "plugin_id": "dry-run",
                        "bundle_sha256": "0" * 64,
                        "command": ["python3", "-c", check_code],
                        "stdin": script_content,
                        "timeout_seconds": 5,
                    },
                )
            if resp.status_code == 200:
                data = resp.json()
                if data.get("ok") or data.get("exit_code") == 0:
                    return True, None, "sandbox"
                return False, f"Sandbox syntax check failed: {str(data.get('stderr') or '')[:240]}", "sandbox"
        except httpx.HTTPError:
            # Fall back to AST validation when sandbox is transiently unreachable during dry-run.
            pass
    return True, None, "ast"


async def run_skill_dry_run(
    body: SkillDryRunRequest,
    settings: Settings,
    *,
    sandbox_transport: httpx.AsyncBaseTransport | None = None,
) -> SkillDryRunResponse:
    """Validate frontmatter, tool allowlist, size, and Tier B script syntax without persisting."""
    rendered = render_skill_md(
        name=body.name,
        description=body.description,
        when_to_use=body.when_to_use,
        instructions=body.instructions,
        allowed_tools=body.allowed_tools,
        raw_skill_md=body.raw_skill_md,
        script_filename=body.script_filename if body.script_content else None,
        reference_filename=body.reference_filename if body.reference_content else None,
    )
    errors: list[str] = []
    warnings: list[str] = []
    trust_tier: TrustTier = "tier_a_declarative"
    syntax_checked_in: Literal["none", "ast", "sandbox"] = "none"
    slug = slugify_id(body.name, fallback="playbook")

    try:
        slug, zip_bytes = build_authored_zip(
            name=body.name,
            version="1.0.0",
            skill_md=rendered,
            reference_filename=body.reference_filename,
            reference_content=body.reference_content,
            script_filename=body.script_filename,
            script_content=body.script_content,
            description=body.description,
        )
        parsed = parse_plugin_bundle(
            zip_bytes,
            source_type="zip",
            source_uri=f"authored:{slug}",
            scope="project",
            project_id="prj_default",
            allow_auto_activate_tier_a=False,
            max_bundle_bytes=settings.plugin_max_bundle_bytes,
            max_extracted_bytes=settings.plugin_max_extracted_bytes,
        )
        trust_tier = parsed.plugin.trust_tier
        warnings.extend(parsed.warnings)
        for skill in parsed.skills:
            unknown = [t for t in skill.allowed_tools if t not in KNOWN_TOOL_NAMES]
            if unknown:
                warnings.append(f"Unknown tool name(s) in allowed-tools: {', '.join(unknown)}")
    except BundleValidationError as exc:
        errors.append(str(exc))

    if body.script_filename and body.script_content and body.script_content.strip():
        ok, err_msg, checked_in = await _check_python_syntax(
            body.script_filename.strip(),
            body.script_content,
            settings,
            sandbox_transport=sandbox_transport,
        )
        syntax_checked_in = checked_in
        if not ok and err_msg:
            errors.append(err_msg)
        trust_tier = "tier_b_sandbox"

    if trust_tier == "tier_b_sandbox":
        warnings.append("Tier B (contains script): requires Admin approval and runs in isolated vernier-sandbox.")

    return SkillDryRunResponse(
        ok=len(errors) == 0,
        slug=slug,
        trust_tier=trust_tier,
        estimated_tokens=max(1, len(rendered) // 4),
        errors=errors,
        warnings=warnings,
        rendered_skill_md=rendered,
        syntax_checked_in=syntax_checked_in,
    )

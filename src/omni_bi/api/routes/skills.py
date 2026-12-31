"""Runtime universal plugin installation, approval, rollback, delete, diff, and skills catalog."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, cast

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from omni_bi.api.deps import ProjectDep, ServicesDep
from omni_bi.plugins.authoring import (
    SkillAuthorRequest,
    SkillAuthorResponse,
    SkillDryRunRequest,
    SkillDryRunResponse,
    build_authored_zip,
    render_skill_md,
    run_skill_dry_run,
)
from omni_bi.plugins.builtin_skills import research_pack_to_skill
from omni_bi.plugins.bundle_importer import (
    fetch_remote_bundle,
    load_plugin_bundle,
    parse_plugin_bundle,
    store_plugin_bundle,
)
from omni_bi.plugins.lifecycle import (
    broadcast_plugin_reload,
    build_skill_diff,
    merge_version_history,
    promote_pending_upgrade,
    stage_pending_upgrade,
)
from omni_bi.plugins.skill_models import (
    BundleValidationError,
    PluginInstallRequest,
    PluginRecord,
    PluginRollbackRequest,
    PluginSourceType,
    PluginStatus,
    ScopeKind,
    SkillCommandSpec,
    SkillDiffResponse,
    SkillSpec,
    SkillStatus,
)
from omni_bi.runtime_settings import load_security_settings
from omni_bi.security.audit import record_audit_event
from omni_bi.security.auth import AuthPrincipal, Role, get_current_principal
from omni_bi.security.rbac import has_role, require_role, resolve_effective_role

router = APIRouter(tags=["skills"])


class PluginInstallResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    plugin: PluginRecord
    skills: list[SkillSpec]
    warnings: list[str] = Field(default_factory=list)
    bundle_uri: str


class UnifiedSkillsCatalogResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    builtin_skills: list[SkillSpec] = Field(default_factory=list)
    installed_plugins: list[PluginRecord] = Field(default_factory=list)
    active_skills: list[SkillSpec] = Field(default_factory=list)
    draft_skills: list[SkillSpec] = Field(default_factory=list)
    commands: list[SkillCommandSpec] = Field(default_factory=list)


def _required_admin_role(record: PluginRecord) -> Role:
    if record.scope == "global" or record.trust_tier in ("tier_b_sandbox", "tier_c_mcp"):
        return "admin"
    return "approver"


@router.post("/plugins/install", response_model=PluginInstallResponse, status_code=201)
async def install_plugin(
    request: Request,
    services: ServicesDep,
    principal: Annotated[AuthPrincipal, Depends(require_role("analyst"))],
) -> PluginInstallResponse:
    """Install a Claude Code plugin or `agentskills.io` skill via `.zip` upload or HTTPS URL."""
    content_type = (request.headers.get("content-type") or "").lower()
    source_type: PluginSourceType = "zip"
    source_uri: str | None = None
    scope: ScopeKind = "project"
    project_id: str | None = request.query_params.get("project_id") or "prj_default"
    auto_enable = False
    archive_bytes: bytes

    if "multipart/form-data" in content_type:
        form = await request.form()
        upload = form.get("file")
        if upload is None or not hasattr(upload, "read"):
            raise HTTPException(422, "multipart upload must include a `file` field")
        archive_bytes = await upload.read(services.settings.plugin_max_bundle_bytes + 1)  # type: ignore[misc]
        raw_scope = str(form.get("scope") or "project")
        if raw_scope not in ("global", "project"):
            raise HTTPException(422, "scope must be 'global' or 'project'")
        scope = cast(ScopeKind, raw_scope)
        raw_pid = form.get("project_id")
        if isinstance(raw_pid, str) and raw_pid.strip():
            project_id = raw_pid.strip()
        auto_enable = str(form.get("auto_enable") or "").lower() in ("1", "true", "yes")
        source_uri = getattr(upload, "filename", None)
    else:
        try:
            body = PluginInstallRequest.model_validate(await request.json())
        except (ValueError, ValidationError) as exc:
            raise HTTPException(422, str(exc)) from exc
        scope = body.scope
        if body.project_id:
            project_id = body.project_id
        auto_enable = body.auto_enable
        source_type = "git" if body.source_type in ("git", "agentskills") else body.source_type
        try:
            archive_bytes, source_uri = await fetch_remote_bundle(
                body.url_or_slug, body.ref, services.settings, services.fetcher
            )
        except BundleValidationError as exc:
            raise HTTPException(400, str(exc)) from exc

    effective_role = await resolve_effective_role(request, principal, project_id)
    if scope == "global" and not has_role(effective_role, "admin"):
        raise HTTPException(403, "global plugins require admin role")
    if scope == "project":
        await services.require_project(project_id or "prj_default")
    else:
        project_id = None

    try:
        parsed = parse_plugin_bundle(
            archive_bytes,
            source_type=source_type,
            source_uri=source_uri,
            scope=scope,
            project_id=project_id,
            auto_enable=auto_enable,
            allow_auto_activate_tier_a=services.settings.plugin_allow_auto_activate_tier_a,
            max_bundle_bytes=services.settings.plugin_max_bundle_bytes,
            max_extracted_bytes=services.settings.plugin_max_extracted_bytes,
        )
    except BundleValidationError as exc:
        raise HTTPException(400, str(exc)) from exc

    existing = await services.store.get_plugin(parsed.plugin.plugin_id)
    if existing is not None:
        if existing.scope != scope or existing.project_id != project_id:
            raise HTTPException(
                409,
                f"plugin_id {parsed.plugin.plugin_id!r} already exists in a different scope or project",
            )
        if existing.scope == "global" and not has_role(effective_role, "admin"):
            raise HTTPException(403, "updating a global plugin requires admin role")

    bundle_uri = store_plugin_bundle(
        services.blobs, parsed.plugin.plugin_id, parsed.bundle_sha256, parsed.tarball_bytes
    )

    if (
        existing is not None
        and existing.status == "active"
        and parsed.plugin.status != "active"
        and parsed.bundle_sha256 != existing.active_sha256
    ):
        staged = stage_pending_upgrade(existing, parsed.plugin, parsed.skills, principal.subject)
        saved = await services.store.upsert_plugin(staged, skills=None)
        returned_skills = parsed.skills
    else:
        record = merge_version_history(existing, parsed.plugin, principal.subject)
        if record.status == "active":
            record = record.model_copy(
                update={"approved_by": principal.subject, "approved_at": datetime.now(UTC)}
            )
        saved = await services.store.upsert_plugin(record, parsed.skills)
        returned_skills = parsed.skills

    await record_audit_event(
        services.store,
        action="plugin.installed",
        actor_id=principal.subject,
        actor_role=effective_role,
        target_type="plugin",
        target_id=saved.plugin_id,
        project_id=saved.project_id,
        outcome="ok",
        details={
            "version": parsed.plugin.active_version,
            "bundle_sha256": parsed.bundle_sha256,
            "trust_tier": parsed.plugin.trust_tier,
            "status": saved.status,
            "staged_upgrade": "pending_upgrade" in saved.manifest.raw_manifest,
            "skill_count": len(returned_skills),
        },
    )
    if saved.status == "active" and "pending_upgrade" not in saved.manifest.raw_manifest:
        await broadcast_plugin_reload(services, saved, "updated" if existing else "activated")
    return PluginInstallResponse(
        plugin=saved, skills=returned_skills, warnings=parsed.warnings, bundle_uri=bundle_uri
    )


@router.get("/plugins/installed", response_model=list[PluginRecord])
async def list_installed_plugins(
    services: ServicesDep,
    project: ProjectDep,
    scope: ScopeKind | None = None,
    status: PluginStatus | None = None,
) -> list[PluginRecord]:
    return await services.store.list_plugins(
        scope=scope, project_id=None if scope == "global" else project.id, status=status
    )


@router.get("/plugins/installed/{plugin_id}", response_model=PluginRecord)
async def get_installed_plugin(
    plugin_id: str, services: ServicesDep, project: ProjectDep
) -> PluginRecord:
    record = await services.store.get_plugin(plugin_id)
    if record is None or (record.scope == "project" and record.project_id != project.id):
        raise HTTPException(404, "plugin not found")
    return record


@router.get("/plugins/installed/{plugin_id}/diff", response_model=SkillDiffResponse)
async def get_plugin_diff(
    plugin_id: str, services: ServicesDep, project: ProjectDep
) -> SkillDiffResponse:
    record = await services.store.get_plugin(plugin_id)
    if record is None or (record.scope == "project" and record.project_id != project.id):
        raise HTTPException(404, "plugin not found")
    skills = await services.store.list_skills(project_id=project.id, plugin_id=plugin_id)
    return build_skill_diff(record, skills)


@router.delete("/plugins/installed/{plugin_id}", status_code=204)
async def delete_installed_plugin(
    plugin_id: str,
    request: Request,
    services: ServicesDep,
    principal: Annotated[AuthPrincipal, Depends(require_role("approver"))],
) -> Response:
    record = await services.store.get_plugin(plugin_id)
    if record is None:
        raise HTTPException(404, "plugin not found")
    effective_role = await resolve_effective_role(request, principal, record.project_id)
    required_role = _required_admin_role(record)
    if not has_role(effective_role, required_role):
        raise HTTPException(403, f"deleting {record.trust_tier} plugin requires {required_role} role")
    await services.store.delete_plugin(plugin_id)
    await record_audit_event(
        services.store,
        action="plugin.deleted",
        actor_id=principal.subject,
        actor_role=effective_role,
        target_type="plugin",
        target_id=plugin_id,
        project_id=record.project_id,
        outcome="ok",
    )
    await broadcast_plugin_reload(services, record, "deleted")
    return Response(status_code=204)


@router.post("/plugins/{plugin_id}/approve", response_model=PluginRecord)
async def approve_plugin(
    plugin_id: str,
    request: Request,
    services: ServicesDep,
    principal: Annotated[AuthPrincipal, Depends(get_current_principal)],
) -> PluginRecord:
    record = await services.store.get_plugin(plugin_id)
    if record is None:
        raise HTTPException(404, "plugin not found")
    effective_role = await resolve_effective_role(request, principal, record.project_id)
    pending = record.manifest.raw_manifest.get("pending_upgrade")
    effective_tier = (
        str(pending.get("trust_tier"))
        if isinstance(pending, dict) and pending.get("trust_tier")
        else record.trust_tier
    )
    required_role = (
        "admin"
        if (record.scope == "global" or effective_tier in ("tier_b_sandbox", "tier_c_mcp"))
        else "approver"
    )
    if not has_role(effective_role, required_role):
        raise HTTPException(403, f"approving {effective_tier} plugin requires {required_role} role")

    try:
        promoted = promote_pending_upgrade(services, record, approver_id=principal.subject)
    except (FileNotFoundError, BundleValidationError) as exc:
        raise HTTPException(400, str(exc)) from exc
    if promoted is not None:
        promoted_record, promoted_skills = promoted
        updated = await services.store.upsert_plugin(promoted_record, promoted_skills)
        reload_action = "updated"
    else:
        found = await services.store.update_plugin_status(
            plugin_id,
            "active",
            skill_status="active",
            approved_by=principal.subject,
            approved_at=datetime.now(UTC),
        )
        assert found is not None
        updated = found
        reload_action = "activated"

    await record_audit_event(
        services.store,
        action="plugin.approved",
        actor_id=principal.subject,
        actor_role=effective_role,
        target_type="plugin",
        target_id=plugin_id,
        project_id=updated.project_id,
        outcome="ok",
        details={"trust_tier": updated.trust_tier, "bundle_sha256": updated.active_sha256},
    )
    await broadcast_plugin_reload(services, updated, reload_action)
    return updated


@router.post("/plugins/{plugin_id}/disable", response_model=PluginRecord)
async def disable_plugin(
    plugin_id: str,
    request: Request,
    services: ServicesDep,
    principal: Annotated[AuthPrincipal, Depends(require_role("approver"))],
) -> PluginRecord:
    record = await services.store.get_plugin(plugin_id)
    if record is None:
        raise HTTPException(404, "plugin not found")
    effective_role = await resolve_effective_role(request, principal, record.project_id)
    if record.scope == "global" and not has_role(effective_role, "admin"):
        raise HTTPException(403, "disabling global plugin requires admin role")
    updated = await services.store.update_plugin_status(
        plugin_id, "disabled", skill_status="deprecated"
    )
    assert updated is not None
    await record_audit_event(
        services.store,
        action="plugin.disabled",
        actor_id=principal.subject,
        actor_role=effective_role,
        target_type="plugin",
        target_id=plugin_id,
        project_id=updated.project_id,
        outcome="ok",
    )
    await broadcast_plugin_reload(services, updated, "disabled")
    return updated


@router.post("/plugins/{plugin_id}/rollback", response_model=PluginRecord)
async def rollback_plugin(
    plugin_id: str,
    body: PluginRollbackRequest,
    request: Request,
    services: ServicesDep,
    principal: Annotated[AuthPrincipal, Depends(require_role("approver"))],
) -> PluginRecord:
    record = await services.store.get_plugin(plugin_id)
    if record is None:
        raise HTTPException(404, "plugin not found")
    effective_role = await resolve_effective_role(request, principal, record.project_id)
    if not has_role(effective_role, _required_admin_role(record)):
        raise HTTPException(403, "rolling back this plugin requires admin role")
    history = record.manifest.raw_manifest.get("version_history")
    if not isinstance(history, list) or not any(
        isinstance(h, dict) and h.get("bundle_sha256") == body.bundle_sha256 for h in history
    ):
        raise HTTPException(404, "bundle_sha256 not found in plugin version history")
    try:
        tarball = load_plugin_bundle(services.blobs, plugin_id, body.bundle_sha256)
        reparsed = parse_plugin_bundle(
            tarball,
            source_type=record.source_type,
            source_uri=record.source_uri,
            scope=record.scope,
            project_id=record.project_id,
            max_bundle_bytes=services.settings.plugin_max_bundle_bytes,
            max_extracted_bytes=services.settings.plugin_max_extracted_bytes,
        )
    except (FileNotFoundError, BundleValidationError) as exc:
        raise HTTPException(400, str(exc)) from exc

    restored_raw = dict(reparsed.plugin.manifest.raw_manifest)
    restored_raw["version_history"] = history
    skill_status: SkillStatus = "active" if record.status == "active" else "draft"
    restored = reparsed.plugin.model_copy(
        update={
            "plugin_id": record.plugin_id,
            "status": record.status,
            "approved_by": principal.subject,
            "approved_at": datetime.now(UTC),
            "created_at": record.created_at,
            "manifest": reparsed.plugin.manifest.model_copy(update={"raw_manifest": restored_raw}),
        }
    )
    saved = await services.store.upsert_plugin(
        restored, [s.model_copy(update={"status": skill_status}) for s in reparsed.skills]
    )
    await record_audit_event(
        services.store,
        action="plugin.rolled_back",
        actor_id=principal.subject,
        actor_role=effective_role,
        target_type="plugin",
        target_id=plugin_id,
        project_id=saved.project_id,
        outcome="ok",
        details={"bundle_sha256": body.bundle_sha256, "version": saved.active_version},
    )
    await broadcast_plugin_reload(services, saved, "rolled_back")
    return saved


@router.get("/skills", response_model=list[SkillSpec])
async def list_skills(
    services: ServicesDep,
    project: ProjectDep,
    status: Annotated[SkillStatus | None, Query()] = None,
    plugin_id: Annotated[str | None, Query()] = None,
) -> list[SkillSpec]:
    return await services.store.list_skills(
        project_id=project.id, status=status, plugin_id=plugin_id
    )


@router.get("/skills/catalog", response_model=UnifiedSkillsCatalogResponse)
async def get_skills_catalog(
    services: ServicesDep, project: ProjectDep
) -> UnifiedSkillsCatalogResponse:
    packs = await services.store.list_research_packs()
    plugins = await services.store.list_plugins(project_id=project.id)
    skills = await services.store.list_skills(project_id=project.id)
    commands = [
        SkillCommandSpec.model_validate(item)
        for p in plugins
        if p.status == "active"
        for item in (p.manifest.raw_manifest.get("commands_meta") or [])
        if isinstance(item, dict)
    ]
    return UnifiedSkillsCatalogResponse(
        builtin_skills=[research_pack_to_skill(p) for p in packs],
        installed_plugins=plugins,
        active_skills=[s for s in skills if s.status == "active"],
        draft_skills=[s for s in skills if s.status == "draft"],
        commands=commands,
    )


@router.get("/skills/commands", response_model=list[SkillCommandSpec])
async def list_skill_commands(
    services: ServicesDep, project: ProjectDep
) -> list[SkillCommandSpec]:
    plugins = await services.store.list_plugins(project_id=project.id, status="active")
    return [
        SkillCommandSpec.model_validate(item)
        for plugin in plugins
        for item in (plugin.manifest.raw_manifest.get("commands_meta") or [])
        if isinstance(item, dict)
    ]


@router.post("/skills/dry-run", response_model=SkillDryRunResponse)
async def dry_run_skill(
    body: SkillDryRunRequest,
    services: ServicesDep,
    principal: Annotated[AuthPrincipal, Depends(require_role("analyst"))],
) -> SkillDryRunResponse:
    """Validate Playbook frontmatter, tool names, and Tier B script syntax without persisting."""
    del principal
    transport = services.extras.get("sandbox_dry_run_transport")
    return await run_skill_dry_run(body, services.settings, sandbox_transport=transport)


@router.post("/skills/author", response_model=SkillAuthorResponse, status_code=201)
async def author_skill(
    body: SkillAuthorRequest,
    request: Request,
    services: ServicesDep,
    principal: Annotated[AuthPrincipal, Depends(require_role("analyst"))],
) -> SkillAuthorResponse:
    """Create a compliant `SKILL.md` Playbook bundle from the Visual Playbook Builder."""
    scope: ScopeKind = body.scope
    project_id: str | None = body.project_id or "prj_default"
    effective_role = await resolve_effective_role(request, principal, project_id)
    if scope == "global" and not has_role(effective_role, "admin"):
        raise HTTPException(403, "global playbooks require admin role")
    if scope == "project":
        await services.require_project(project_id or "prj_default")
    else:
        project_id = None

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
    try:
        slug, archive_bytes = build_authored_zip(
            name=body.name,
            version=body.version,
            skill_md=rendered,
            reference_filename=body.reference_filename,
            reference_content=body.reference_content,
            script_filename=body.script_filename,
            script_content=body.script_content,
            description=body.description,
        )
        sec = await load_security_settings(services.store, services.settings)
        parsed = parse_plugin_bundle(
            archive_bytes,
            source_type="zip",
            source_uri=f"authored:{slug}",
            scope=scope,
            project_id=project_id,
            auto_enable=True,
            allow_auto_activate_tier_a=sec.plugin_allow_auto_activate_tier_a,
            max_bundle_bytes=services.settings.plugin_max_bundle_bytes,
            max_extracted_bytes=services.settings.plugin_max_extracted_bytes,
        )
    except BundleValidationError as exc:
        raise HTTPException(400, str(exc)) from exc

    existing = await services.store.get_plugin(parsed.plugin.plugin_id)
    if existing is not None and (existing.scope != scope or existing.project_id != project_id):
        raise HTTPException(
            409,
            f"playbook {parsed.plugin.plugin_id!r} already exists in a different scope or project",
        )
    bundle_uri = store_plugin_bundle(
        services.blobs, parsed.plugin.plugin_id, parsed.bundle_sha256, parsed.tarball_bytes
    )
    record = merge_version_history(existing, parsed.plugin, principal.subject)
    if record.status == "active":
        record = record.model_copy(
            update={"approved_by": principal.subject, "approved_at": datetime.now(UTC)}
        )
    saved = await services.store.upsert_plugin(record, parsed.skills)
    await record_audit_event(
        services.store,
        action="plugin.installed",
        actor_id=principal.subject,
        actor_role=effective_role,
        target_type="plugin",
        target_id=saved.plugin_id,
        project_id=saved.project_id,
        outcome="ok",
        details={
            "authored": True,
            "trust_tier": saved.trust_tier,
            "status": saved.status,
            "bundle_sha256": parsed.bundle_sha256,
        },
    )
    if saved.status == "active":
        await broadcast_plugin_reload(services, saved, "updated" if existing else "activated")
    return SkillAuthorResponse(
        plugin=saved,
        skills=parsed.skills,
        bundle_uri=bundle_uri,
        rendered_skill_md=rendered,
        warnings=parsed.warnings,
    )


@router.get("/skills/{skill_id}", response_model=SkillSpec)
async def get_skill(skill_id: str, services: ServicesDep, project: ProjectDep) -> SkillSpec:
    skill = await services.store.get_skill(skill_id, project_id=project.id)
    if skill is None:
        raise HTTPException(404, "skill not found")
    return skill

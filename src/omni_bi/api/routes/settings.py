"""v2.1 settings, user preferences (`USER.md`), model catalog, and admin provider routes."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Annotated, Any, cast

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from omni_bi.api.deps import ServicesDep
from omni_bi.models import WorkspaceSettings
from omni_bi.provider_probe import mask_provider, test_provider_connectivity
from omni_bi.runtime_settings import (
    GLOBAL_SCOPE,
    SECURITY_CATEGORY,
    load_security_settings,
)
from omni_bi.security.audit import record_audit_event
from omni_bi.security.auth import AuthPrincipal, get_current_principal
from omni_bi.security.rbac import require_role
from omni_bi.security.secrets import SecretsCipher, SecretsError
from omni_bi.store.redis_setup import CHANNEL_SETTINGS_UPDATED
from omni_bi.telemetry_usage import (
    BudgetStatus,
    UserBudgetStatus,
    check_project_budget,
    check_user_budget,
)
from vernier_contracts.settings_v2 import (
    USER_MEMORY_CHAR_LIMIT,
    LlmProviderPublic,
    ModelCatalogItem,
    ProviderKind,
    RuntimeLimitsConfig,
    SecuritySettingsConfig,
    SettingsUpdatedEvent,
    UserPreferences,
)

router = APIRouter(tags=["settings"])

_PREFS_CATEGORY = "preferences"


class ProjectSettingsResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: str
    active_pack_id: str = "general"
    available_packs: list[dict[str, str]] = Field(default_factory=list)
    web_search_enabled: bool = False
    web_search_configured: bool = False
    enabled_skill_ids: list[str] = Field(default_factory=list)
    available_skills: list[dict[str, str]] = Field(default_factory=list)
    budget: BudgetStatus


class ProjectSettingsPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    active_pack_id: str | None = Field(default=None, min_length=1, max_length=64)
    web_search_enabled: bool | None = None
    enabled_skill_ids: list[str] | None = None


class MySettingsResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_id: str
    email: str | None = None
    role: str
    preferences: UserPreferences
    default_model_id: str | None = None
    user_memory: str = ""
    user_memory_char_limit: int = USER_MEMORY_CHAR_LIMIT
    budget: UserBudgetStatus


class MySettingsPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    preferences: UserPreferences | None = None
    default_model_id: str | None = None
    update_default_model: bool = False
    user_memory: str | None = Field(default=None, max_length=USER_MEMORY_CHAR_LIMIT)


class LlmProviderWriteInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider_id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")
    display_name: str = Field(min_length=1, max_length=120)
    kind: ProviderKind
    base_url: str | None = Field(default=None, max_length=500)
    api_key: str | None = Field(default=None, max_length=4096)
    clear_api_key: bool = False
    models: list[ModelCatalogItem] = Field(default_factory=list)
    enabled: bool = True


class ProviderTestResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ok: bool
    latency_ms: int
    model_count: int = 0
    error: str | None = None


def _cipher(services: ServicesDep) -> SecretsCipher:
    return SecretsCipher(services.settings.omni_bi_master_key)


def _fallback_models(services: ServicesDep) -> list[ModelCatalogItem]:
    primary = services.settings.llm_model
    fast = services.settings.modular.llm.models.fast.strip()
    provider = services.settings.llm_provider
    items = [
        ModelCatalogItem(
            model_id=primary,
            provider_id=provider,
            display_name=primary,
            tier="deep_research",
            context_window=128_000,
            user_selectable=True,
        )
    ]
    if fast and fast != primary:
        items.append(
            ModelCatalogItem(
                model_id=fast,
                provider_id=provider,
                display_name=fast,
                tier="fast",
                context_window=128_000,
                user_selectable=True,
            )
        )
    return items


async def list_selectable_models(services: Any) -> list[ModelCatalogItem]:
    providers = await services.store.list_llm_providers()
    models: list[ModelCatalogItem] = []
    for prov in providers:
        if not prov.get("enabled", True):
            continue
        for raw_model in prov.get("models") or []:
            item = ModelCatalogItem.model_validate(
                {**raw_model, "provider_id": prov["provider_id"]}
            )
            if item.user_selectable and item.tier != "embedding":
                models.append(item)
    return models if models else _fallback_models(services)


async def _list_selectable_models(services: Any) -> list[ModelCatalogItem]:
    return await list_selectable_models(services)


async def _publish_settings_event(
    services: ServicesDep, *, category: str, keys: list[str], actor_id: str
) -> None:
    publish_control = getattr(services.bus, "publish_control", None)
    if callable(publish_control):
        await cast(Callable[..., Awaitable[int]], publish_control)(
            CHANNEL_SETTINGS_UPDATED,
            SettingsUpdatedEvent(
                scope="global",
                category=category,
                keys=keys,
                updated_at=datetime.now(UTC).isoformat(),
                updated_by=actor_id,
            ),
        )


def _encrypt_optional_key(cipher: SecretsCipher, api_key: str | None) -> str | None:
    if api_key is None or not api_key.strip():
        return None
    try:
        return cipher.encrypt_text(api_key.strip())
    except SecretsError as exc:
        raise HTTPException(503, str(exc)) from exc


@router.get("/models/available", response_model=list[ModelCatalogItem])
async def get_available_models(
    services: ServicesDep,
    _principal: Annotated[AuthPrincipal, Depends(require_role("viewer"))],
) -> list[ModelCatalogItem]:
    """Return admin-allowlisted selectable models for the user model switcher."""
    del _principal
    return await _list_selectable_models(services)


@router.get("/settings/me", response_model=MySettingsResponse)
async def get_my_settings(
    services: ServicesDep,
    principal: Annotated[AuthPrincipal, Depends(get_current_principal)],
) -> MySettingsResponse:
    """Return current user's preferences, default model, bounded `USER.md`, and MTD quota."""
    user_row = await services.store.get_local_user_by_id(principal.subject)
    if user_row is not None:
        raw_prefs = dict(user_row.get("preferences") or {})
        default_model = user_row.get("default_model_id")
    else:
        raw_prefs = await services.store.get_runtime_settings(
            f"user:{principal.subject}", _PREFS_CATEGORY
        )
        default_model = raw_prefs.get("default_model_id")
    prefs = UserPreferences.model_validate(
        {k: v for k, v in raw_prefs.items() if k in UserPreferences.model_fields}
    )
    mem = await services.store.get_agent_memory("user", principal.subject)
    limits = services.runtime_config.effective_limits()
    budget = await check_user_budget(services.store, limits, principal.subject)
    return MySettingsResponse(
        user_id=principal.subject,
        email=principal.email or (str(user_row["email"]) if user_row else None),
        role=principal.role,
        preferences=prefs,
        default_model_id=str(default_model) if default_model else prefs.default_model_id,
        user_memory=str(mem["content"]) if mem else "",
        user_memory_char_limit=USER_MEMORY_CHAR_LIMIT,
        budget=budget,
    )


@router.patch("/settings/me", response_model=MySettingsResponse)
async def patch_my_settings(
    body: MySettingsPatch,
    services: ServicesDep,
    principal: Annotated[AuthPrincipal, Depends(get_current_principal)],
) -> MySettingsResponse:
    """Update user preferences, default allowlisted model, and/or bounded `USER.md` memory."""
    chosen_model: str | None = body.default_model_id
    should_update_model = body.update_default_model or (body.default_model_id is not None)
    if body.preferences is not None and body.preferences.default_model_id is not None and not should_update_model:
        chosen_model = body.preferences.default_model_id
        should_update_model = True

    if should_update_model and chosen_model:
        limits = services.runtime_config.effective_limits()
        if not limits.allow_user_model_override and principal.role != "admin":
            raise HTTPException(
                403, "user model overrides are disabled by your administrator"
            )
        allowed_ids = {m.model_id for m in await _list_selectable_models(services)}
        if chosen_model not in allowed_ids:
            raise HTTPException(403, f"model '{chosen_model}' is not in the admin allowlist")

    user_row = await services.store.get_local_user_by_id(principal.subject)
    if user_row is not None:
        kwargs: dict[str, Any] = {}
        if body.preferences is not None:
            prefs_data = body.preferences.model_dump(mode="json")
            if should_update_model:
                prefs_data["default_model_id"] = chosen_model
            kwargs["preferences"] = prefs_data
        if should_update_model:
            kwargs["default_model_id"] = chosen_model
        if kwargs:
            await services.store.update_local_user(principal.subject, **kwargs)
    else:
        updates: dict[str, Any] = {}
        if body.preferences is not None:
            updates.update(body.preferences.model_dump(mode="json"))
        if should_update_model:
            updates["default_model_id"] = chosen_model
        if updates:
            await services.store.upsert_runtime_settings(
                f"user:{principal.subject}",
                _PREFS_CATEGORY,
                updates,
                updated_by=principal.subject,
            )

    if body.user_memory is not None:
        await services.store.upsert_agent_memory(
            "user",
            principal.subject,
            body.user_memory,
            char_limit=USER_MEMORY_CHAR_LIMIT,
            updated_by=principal.subject,
        )

    return await get_my_settings(services, principal)


@router.get(
    "/settings/projects/{project_id}",
    response_model=ProjectSettingsResponse,
    dependencies=[Depends(require_role("analyst"))],
)
async def get_project_settings(
    project_id: str,
    services: ServicesDep,
) -> ProjectSettingsResponse:
    """Return project-level Research Pack, web access, enabled skills, and budget status."""
    await services.require_project(project_id)
    raw = await services.store.get_runtime_settings(f"project:{project_id}", _PREFS_CATEGORY)
    packs = await services.store.list_research_packs()
    skills_rows = await services.store.list_skills(project_id=project_id, status="active")
    ws = await services.store.get_workspace_settings()
    limits = services.runtime_config.effective_limits()
    budget = await check_project_budget(
        services.store, services.settings, project_id, limits=limits
    )
    return ProjectSettingsResponse(
        project_id=project_id,
        active_pack_id=str(raw.get("active_pack_id") or "general"),
        available_packs=[{"pack_id": p.pack_id, "name": p.name} for p in packs if p.enabled],
        web_search_enabled=ws.web_search_enabled,
        web_search_configured=services.search is not None or bool(services.search_providers),
        enabled_skill_ids=[str(s) for s in (raw.get("enabled_skill_ids") or [])],
        available_skills=[
            {"skill_id": s.skill_id, "name": s.name, "description": s.description}
            for s in skills_rows
        ],
        budget=budget,
    )


@router.patch("/settings/projects/{project_id}", response_model=ProjectSettingsResponse)
async def patch_project_settings(
    project_id: str,
    body: ProjectSettingsPatch,
    services: ServicesDep,
    principal: Annotated[AuthPrincipal, Depends(require_role("analyst"))],
) -> ProjectSettingsResponse:
    """Update project Research Pack, enabled skills, and (admin-only) web search toggle."""
    await services.require_project(project_id)
    updates: dict[str, Any] = {}
    if body.active_pack_id is not None:
        pack_ids = {p.pack_id for p in await services.store.list_research_packs()}
        if body.active_pack_id not in pack_ids:
            raise HTTPException(404, f"research pack '{body.active_pack_id}' not found")
        updates["active_pack_id"] = body.active_pack_id
    if body.enabled_skill_ids is not None:
        updates["enabled_skill_ids"] = list(dict.fromkeys(body.enabled_skill_ids))
    if updates:
        await services.store.upsert_runtime_settings(
            f"project:{project_id}",
            _PREFS_CATEGORY,
            updates,
            updated_by=principal.subject,
        )
    if body.web_search_enabled is not None:
        if principal.role != "admin":
            raise HTTPException(403, "only admins can toggle workspace web search")
        current_ws = await services.store.get_workspace_settings()
        next_ws = WorkspaceSettings(
            **{**current_ws.model_dump(), "web_search_enabled": body.web_search_enabled}
        )
        await services.store.set_workspace_settings(next_ws)
    await record_audit_event(
        services.store,
        action="config.updated",
        actor_id=principal.subject,
        actor_role=principal.role,
        target_type="project_settings",
        target_id=project_id,
        project_id=project_id,
        details=body.model_dump(exclude_none=True),
    )
    return await get_project_settings(project_id, services)


@router.get(
    "/admin/settings/security",
    response_model=SecuritySettingsConfig,
    dependencies=[Depends(require_role("admin"))],
)
async def get_admin_security_settings(services: ServicesDep) -> SecuritySettingsConfig:
    """Return DB-backed security, skill approval, reflector, and egress policies."""
    return await load_security_settings(services.store, services.settings)


@router.put("/admin/settings/security", response_model=SecuritySettingsConfig)
async def put_admin_security_settings(
    body: SecuritySettingsConfig,
    services: ServicesDep,
    principal: Annotated[AuthPrincipal, Depends(require_role("admin"))],
) -> SecuritySettingsConfig:
    """Persist security governance settings and broadcast via Redis Pub/Sub."""
    payload = body.model_dump(mode="json")
    await services.store.upsert_runtime_settings(
        GLOBAL_SCOPE,
        SECURITY_CATEGORY,
        payload,
        updated_by=principal.subject,
    )
    await _publish_settings_event(
        services, category=SECURITY_CATEGORY, keys=sorted(payload.keys()), actor_id=principal.subject
    )
    await record_audit_event(
        services.store,
        action="config.updated",
        actor_id=principal.subject,
        actor_role=principal.role,
        target_type="runtime_settings",
        target_id="global:security",
        details=payload,
    )
    return body


@router.get(
    "/admin/settings/limits",
    response_model=RuntimeLimitsConfig,
    dependencies=[Depends(require_role("admin"))],
)
async def get_admin_limits(services: ServicesDep) -> RuntimeLimitsConfig:
    """Return effective DB-backed `RuntimeLimitsConfig`."""
    return services.runtime_config.effective_limits()


@router.put("/admin/settings/limits", response_model=RuntimeLimitsConfig)
async def put_admin_limits(
    body: RuntimeLimitsConfig,
    services: ServicesDep,
    principal: Annotated[AuthPrincipal, Depends(require_role("admin"))],
) -> RuntimeLimitsConfig:
    """Persist runtime limits to Postgres/SQLite and hot-reload all replicas via Redis."""
    saved = await services.runtime_config.apply_and_publish(
        services.store,
        services.bus,
        body,
        actor_id=principal.subject,
    )
    await record_audit_event(
        services.store,
        action="config.updated",
        actor_id=principal.subject,
        actor_role=principal.role,
        target_type="runtime_settings",
        target_id="global:limits",
        details=saved.model_dump(mode="json"),
    )
    return saved


@router.get(
    "/admin/providers",
    response_model=list[LlmProviderPublic],
    dependencies=[Depends(require_role("admin"))],
)
async def list_admin_providers(services: ServicesDep) -> list[LlmProviderPublic]:
    """List configured LLM providers with API keys strictly masked."""
    cipher = _cipher(services)
    rows = await services.store.list_llm_providers()
    return [mask_provider(r, cipher) for r in rows]


@router.post("/admin/providers", response_model=LlmProviderPublic, status_code=201)
async def create_admin_provider(
    body: LlmProviderWriteInput,
    services: ServicesDep,
    principal: Annotated[AuthPrincipal, Depends(require_role("admin"))],
) -> LlmProviderPublic:
    """Register a new LLM provider (Fernet-encrypting `api_key` in Core only)."""
    if await services.store.get_llm_provider(body.provider_id) is not None:
        raise HTTPException(409, f"provider '{body.provider_id}' already exists")
    cipher = _cipher(services)
    encrypted = _encrypt_optional_key(cipher, body.api_key)
    models = [
        m.model_copy(update={"provider_id": body.provider_id}).model_dump(mode="json")
        for m in body.models
    ]
    saved = await services.store.upsert_llm_provider(
        {
            "provider_id": body.provider_id,
            "display_name": body.display_name,
            "kind": body.kind,
            "base_url": body.base_url.strip() if body.base_url else None,
            "encrypted_api_key": encrypted,
            "models": models,
            "enabled": body.enabled,
        }
    )
    await _publish_settings_event(
        services, category="models", keys=[body.provider_id], actor_id=principal.subject
    )
    await record_audit_event(
        services.store,
        action="provider.updated",
        actor_id=principal.subject,
        actor_role=principal.role,
        target_type="llm_provider",
        target_id=body.provider_id,
        details={"kind": body.kind, "enabled": body.enabled, "model_count": len(models)},
    )
    return mask_provider(saved, cipher)


@router.put("/admin/providers/{provider_id}", response_model=LlmProviderPublic)
async def update_admin_provider(
    provider_id: str,
    body: LlmProviderWriteInput,
    services: ServicesDep,
    principal: Annotated[AuthPrincipal, Depends(require_role("admin"))],
) -> LlmProviderPublic:
    """Update an LLM provider while preserving its existing encrypted key when omitted."""
    if body.provider_id != provider_id:
        raise HTTPException(400, "provider_id in body must match URL path")
    existing = await services.store.get_llm_provider(provider_id)
    if existing is None:
        raise HTTPException(404, "provider not found")
    cipher = _cipher(services)
    if body.clear_api_key:
        encrypted: str | None = None
    elif body.api_key is not None and body.api_key.strip():
        encrypted = _encrypt_optional_key(cipher, body.api_key)
    else:
        encrypted = existing.get("encrypted_api_key")
    models = [
        m.model_copy(update={"provider_id": provider_id}).model_dump(mode="json")
        for m in body.models
    ]
    saved = await services.store.upsert_llm_provider(
        {
            "provider_id": provider_id,
            "display_name": body.display_name,
            "kind": body.kind,
            "base_url": body.base_url.strip() if body.base_url else None,
            "encrypted_api_key": encrypted,
            "models": models,
            "enabled": body.enabled,
        }
    )
    await _publish_settings_event(
        services, category="models", keys=[provider_id], actor_id=principal.subject
    )
    await record_audit_event(
        services.store,
        action="provider.updated",
        actor_id=principal.subject,
        actor_role=principal.role,
        target_type="llm_provider",
        target_id=provider_id,
        details={"kind": body.kind, "enabled": body.enabled, "model_count": len(models)},
    )
    return mask_provider(saved, cipher)


@router.delete("/admin/providers/{provider_id}", status_code=204)
async def delete_admin_provider(
    provider_id: str,
    services: ServicesDep,
    principal: Annotated[AuthPrincipal, Depends(require_role("admin"))],
) -> None:
    deleted = await services.store.delete_llm_provider(provider_id)
    if not deleted:
        raise HTTPException(404, "provider not found")
    await _publish_settings_event(
        services, category="models", keys=[provider_id], actor_id=principal.subject
    )
    await record_audit_event(
        services.store,
        action="provider.deleted",
        actor_id=principal.subject,
        actor_role=principal.role,
        target_type="llm_provider",
        target_id=provider_id,
        details={"op": "delete"},
    )


@router.post(
    "/admin/providers/{provider_id}/test",
    response_model=ProviderTestResult,
    dependencies=[Depends(require_role("admin"))],
)
async def test_admin_provider(
    provider_id: str,
    services: ServicesDep,
) -> ProviderTestResult:
    """Test provider connectivity in Core respecting `ALLOW_PRIVATE_LLM_HOSTS`."""
    row = await services.store.get_llm_provider(provider_id)
    if row is None:
        raise HTTPException(404, "provider not found")
    transport = services.extras.get("provider_test_transport")
    resolver = services.extras.get("provider_test_resolver")
    kwargs: dict[str, Any] = {
        "cipher": _cipher(services),
        "allow_private_hosts": services.settings.allow_private_llm_hosts,
        "transport": transport,
    }
    if resolver is not None:
        kwargs["resolver"] = resolver
    res = await test_provider_connectivity(row, **kwargs)
    return ProviderTestResult.model_validate(res)

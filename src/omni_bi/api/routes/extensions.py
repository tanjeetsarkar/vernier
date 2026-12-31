"""REST endpoints powering the visible Extensions & Research Packs Catalog (M10.1)."""

from __future__ import annotations

import re
from typing import Annotated, Literal
from urllib.parse import urlparse

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from omni_bi.api.deps import ServicesDep
from omni_bi.config import McpServerConfig
from omni_bi.plugins.mcp_adapter import McpClient, McpError
from omni_bi.plugins.packs import ResearchPack
from omni_bi.security.audit import record_audit_event
from omni_bi.security.auth import AuthPrincipal, get_current_principal
from omni_bi.security.rbac import require_extension_permission, resolve_effective_role
from vernier_contracts.reports_v2 import SectionSlot

router = APIRouter(tags=["extensions"])

_PACK_SLUG_RE = re.compile(r"[^a-z0-9]+")
_SERVER_NAME_RE = re.compile(r"[^a-z0-9_]+")
_DEFAULT_RELATIONS = [
    "COMPETES_WITH",
    "ALTERNATIVE_TO",
    "MADE_BY",
    "HAS_STRENGTH",
    "HAS_RISK",
    "MEASURED_BY",
    "RELATED_TO",
]


class ExtensionConnector(BaseModel):
    id: str
    name: str
    description: str
    status: Literal["ready", "not_configured", "optional"]
    status_label: str
    config_hint: str = ""


class ExtensionMcpServer(BaseModel):
    name: str
    url: str
    allowed_tools: list[str] = Field(default_factory=list)
    discovered_tools: list[str] = Field(default_factory=list)
    enabled: bool = False


class ExtensionAction(BaseModel):
    id: str
    name: str
    description: str
    configured: bool
    requires_approval: bool = True
    config_hint: str = ""


class ExtensionsCatalogResponse(BaseModel):
    research_packs: list[ResearchPack]
    connectors: list[ExtensionConnector]
    mcp_servers: list[ExtensionMcpServer]
    actions: list[ExtensionAction]


class PackUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool | None = None
    name: str | None = Field(default=None, min_length=1, max_length=80)
    description: str | None = Field(default=None, max_length=300)
    trigger_keywords: list[str] | None = None
    default_facets: list[str] | None = None
    entity_types: list[str] | None = None
    relation_types: list[str] | None = None
    suggested_transforms: list[str] | None = None
    blueprint_slots: list[SectionSlot] | None = None


class PackCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pack_id: str | None = Field(default=None, max_length=60)
    name: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=300)
    trigger_keywords: list[str] = Field(default_factory=list, max_length=30)
    default_facets: list[str] = Field(min_length=1, max_length=6)
    entity_types: list[str] = Field(min_length=1, max_length=20)
    relation_types: list[str] = Field(default_factory=lambda: list(_DEFAULT_RELATIONS), max_length=20)
    suggested_transforms: list[str] = Field(default_factory=list, max_length=10)
    blueprint_slots: list[SectionSlot] | None = None
    enabled: bool = True


class McpTestRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=40)
    url: str = Field(min_length=1, max_length=500)
    allowed_tools: list[str] = Field(default_factory=list, max_length=50)
    timeout_seconds: float = Field(default=5.0, gt=0.1, le=10.0)


class McpDiscoveredTool(BaseModel):
    name: str
    description: str = ""
    read_only: bool = True
    allowed: bool = True


class McpTestResponse(BaseModel):
    ok: bool
    server: str
    tools: list[McpDiscoveredTool] = Field(default_factory=list)
    error: str | None = None


def _clean_slug(raw: str, *, fallback: str = "custom_pack") -> str:
    slug = _PACK_SLUG_RE.sub("_", raw.lower()).strip("_")[:48].strip("_")
    return slug or fallback


def _is_read_only_tool(tool: dict[str, object]) -> bool:
    annotations = tool.get("annotations")
    if not isinstance(annotations, dict):
        return True
    if annotations.get("destructiveHint") is True:
        return False
    return annotations.get("readOnlyHint") is not False


def _clean_list(values: list[str]) -> list[str]:
    return list(dict.fromkeys(v.strip() for v in values if v.strip()))


@router.get("/extensions", response_model=ExtensionsCatalogResponse)
async def list_extensions(
    request: Request,
    services: ServicesDep,
    principal: Annotated[AuthPrincipal, Depends(get_current_principal)],
) -> ExtensionsCatalogResponse:
    settings = services.settings
    registry = services.registry
    is_admin = (await resolve_effective_role(request, principal)) == "admin"
    raw_packs = await services.store.list_research_packs()
    bp_map = await services.store.get_runtime_settings("global", "pack_blueprints")
    packs = [
        p.model_copy(
            update={
                "blueprint_slots": [
                    SectionSlot.model_validate(s)
                    for s in (bp_map.get(p.pack_id) or [])
                    if isinstance(s, dict)
                ]
            }
        )
        if bp_map.get(p.pack_id)
        else p
        for p in raw_packs
    ]

    dlt_available = "dlt_connector" in registry.ingestors
    docling_ready = bool(settings.docling_url)
    web_ready = settings.web_search_configured

    connectors = [
        ExtensionConnector(
            id="local_files",
            name="Local Files (CSV / Parquet / JSON)",
            description="Drop or upload spreadsheets, Parquet snapshots, or JSON tables directly into a project.",
            status="ready",
            status_label="Ready",
        ),
        ExtensionConnector(
            id="web_rss",
            name="Web & RSS Monitors",
            description="Track public web pages, articles, and RSS/Atom feeds with automatic deduplication.",
            status="ready" if web_ready else "not_configured",
            status_label="Ready" if web_ready else "Search not configured",
            config_hint=(
                ""
                if (web_ready or not is_admin)
                else "Set WEB_SEARCH_PROVIDER and URL/API key to enable search discovery."
            ),
        ),
        ExtensionConnector(
            id="dlt_connectors",
            name="dlt Connectors (Postgres, REST, GitHub, Stripe)",
            description="Incremental pipelines that validate and promote external data into Silver Parquet tables.",
            status="ready" if dlt_available else "optional",
            status_label="Ready" if dlt_available else "Optional profile",
            config_hint=(
                "Configure source credentials via encrypted secret overrides or environment settings."
                if is_admin
                else ""
            ),
        ),
        ExtensionConnector(
            id="docling_parser",
            name="Docling PDF & Office Parser",
            description="Extracts tables and structured sections from PDF and Office documents (with local pypdf/DOCX fallback).",
            status="ready" if docling_ready else "optional",
            status_label="Connected" if docling_ready else "Local fallback",
            config_hint=(
                ""
                if (docling_ready or not is_admin)
                else "Set DOCLING_URL for full Docling Serve layout parsing."
            ),
        ),
    ]

    discovered_by_prefix: dict[str, list[str]] = {}
    for tool_name in sorted(registry.tools):
        if registry.origin_of(tool_name) == "mcp":
            discovered_by_prefix.setdefault(tool_name, []).append(tool_name)

    mcp_servers = [
        ExtensionMcpServer(
            name=server.name,
            url=server.url if is_admin else "",
            allowed_tools=list(server.allowed_tools),
            discovered_tools=[
                name
                for name in discovered_by_prefix
                if name.startswith(f"mcp_{server.name}_")
            ],
            enabled=settings.mcp_enabled,
        )
        for server in settings.mcp_servers
    ]

    workflow_ready = bool(settings.workflow_webhook_url or settings.webhook_url)
    apprise_ready = settings.apprise_urls is not None and bool(
        settings.apprise_urls.get_secret_value().strip()
    )
    actions = [
        ExtensionAction(
            id="workflows",
            name="n8n / Windmill Workflows",
            description="Trigger signed downstream automation webhooks after explicit human approval.",
            configured=workflow_ready,
            requires_approval=True,
            config_hint=(
                ""
                if (workflow_ready or not is_admin)
                else "Set WORKFLOW_WEBHOOK_URL and WORKFLOW_WEBHOOK_SECRET."
            ),
        ),
        ExtensionAction(
            id="notifications",
            name="Apprise Notifications",
            description="Send alerts to Slack, Email, Discord, or Telegram once approved.",
            configured=apprise_ready,
            requires_approval=True,
            config_hint=(
                ""
                if (apprise_ready or not is_admin)
                else "Set APPRISE_URLS to enable outbound alerts."
            ),
        ),
        ExtensionAction(
            id="report_exports",
            name="Report Exports",
            description="Export living reports as portable Markdown or self-contained HTML.",
            configured=True,
            requires_approval=True,
        ),
    ]

    return ExtensionsCatalogResponse(
        research_packs=packs,
        connectors=connectors,
        mcp_servers=mcp_servers,
        actions=actions,
    )


@router.put(
    "/extensions/packs/{pack_id}",
    response_model=ResearchPack,
    dependencies=[Depends(require_extension_permission("packs"))],
)
async def update_research_pack(
    pack_id: str, body: PackUpdateRequest, services: ServicesDep
) -> ResearchPack:
    existing = await services.store.get_research_pack(pack_id)
    if existing is None:
        raise HTTPException(404, "research pack not found")
    updates: dict[str, object] = {}
    if body.enabled is not None:
        updates["enabled"] = body.enabled
    if not existing.is_builtin:
        if body.name is not None:
            updates["name"] = body.name.strip()
        if body.description is not None:
            updates["description"] = body.description.strip()
        if body.trigger_keywords is not None:
            updates["trigger_keywords"] = _clean_list(body.trigger_keywords)
        if body.default_facets is not None:
            cleaned_facets = _clean_list(body.default_facets)
            if not cleaned_facets:
                raise HTTPException(422, "default_facets cannot be empty")
            updates["default_facets"] = cleaned_facets[:6]
        if body.entity_types is not None:
            cleaned_types = _clean_list(body.entity_types)
            if not cleaned_types:
                raise HTTPException(422, "entity_types cannot be empty")
            updates["entity_types"] = cleaned_types
        if body.relation_types is not None:
            updates["relation_types"] = _clean_list(body.relation_types) or list(_DEFAULT_RELATIONS)
        if body.suggested_transforms is not None:
            updates["suggested_transforms"] = _clean_list(body.suggested_transforms)
    updated = existing.model_copy(update=updates)
    saved = await services.store.upsert_research_pack(updated)
    if body.blueprint_slots is not None and not existing.is_builtin:
        max_slots = services.runtime_config.effective_limits().max_report_slots
        if len(body.blueprint_slots) > max_slots:
            raise HTTPException(
                422,
                f"blueprint_slots has {len(body.blueprint_slots)} slots, exceeding max_report_slots={max_slots}",
            )
        reindexed = [s.model_copy(update={"order": i}) for i, s in enumerate(body.blueprint_slots)]
        await services.store.upsert_runtime_settings(
            "global",
            "pack_blueprints",
            {saved.pack_id: [s.model_dump(mode="json") for s in reindexed]},
        )
        saved = saved.model_copy(update={"blueprint_slots": reindexed})
    return saved


@router.post(
    "/extensions/packs",
    response_model=ResearchPack,
    status_code=201,
    dependencies=[Depends(require_extension_permission("packs"))],
)
async def create_research_pack(
    body: PackCreateRequest, services: ServicesDep
) -> ResearchPack:
    pack_id = _clean_slug(body.pack_id or body.name)
    if await services.store.get_research_pack(pack_id) is not None:
        raise HTTPException(409, f"research pack {pack_id!r} already exists")
    facets = _clean_list(body.default_facets)
    entity_types = _clean_list(body.entity_types)
    if not facets:
        raise HTTPException(422, "default_facets must contain at least one angle")
    if not entity_types:
        raise HTTPException(422, "entity_types must contain at least one type")
    if "Subject" not in entity_types:
        entity_types = ["Subject", *entity_types]
    pack = ResearchPack(
        pack_id=pack_id,
        name=body.name.strip(),
        description=body.description.strip() or f"Custom research blueprint for {body.name.strip()}.",
        trigger_keywords=_clean_list(body.trigger_keywords),
        default_facets=facets[:6],
        entity_types=entity_types,
        relation_types=_clean_list(body.relation_types) or list(_DEFAULT_RELATIONS),
        suggested_transforms=_clean_list(body.suggested_transforms),
        enabled=body.enabled,
        is_builtin=False,
    )
    saved = await services.store.upsert_research_pack(pack)
    if body.blueprint_slots is not None:
        max_slots = services.runtime_config.effective_limits().max_report_slots
        if len(body.blueprint_slots) > max_slots:
            raise HTTPException(
                422,
                f"blueprint_slots has {len(body.blueprint_slots)} slots, exceeding max_report_slots={max_slots}",
            )
        reindexed = [s.model_copy(update={"order": i}) for i, s in enumerate(body.blueprint_slots)]
        await services.store.upsert_runtime_settings(
            "global",
            "pack_blueprints",
            {saved.pack_id: [s.model_dump(mode="json") for s in reindexed]},
        )
        saved = saved.model_copy(update={"blueprint_slots": reindexed})
    return saved


@router.post("/extensions/mcp/test", response_model=McpTestResponse)
async def test_mcp_server(
    body: McpTestRequest,
    services: ServicesDep,
    principal: Annotated[AuthPrincipal, Depends(require_extension_permission("mcp"))],
) -> McpTestResponse:
    parsed = urlparse(body.url.strip())
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise HTTPException(422, "MCP server URL must use http:// or https:// with a valid host")

    clean_name = _SERVER_NAME_RE.sub("_", body.name.strip().lower()).strip("_") or "mcp_server"
    if not clean_name[0].isalpha():
        clean_name = f"s_{clean_name}"
    clean_name = clean_name[:31]

    cfg = McpServerConfig(
        name=clean_name,
        url=body.url.strip(),
        allowed_tools=_clean_list(body.allowed_tools),
        timeout_seconds=min(body.timeout_seconds, 10.0),
    )
    client = McpClient(cfg)
    try:
        await client.initialize()
        raw_tools = await client.list_tools()
    except (McpError, httpx.HTTPError, TimeoutError, ValueError) as exc:
        return McpTestResponse(
            ok=False,
            server=clean_name,
            error=f"{type(exc).__name__}: {str(exc)[:200]}",
        )

    allow_set = set(cfg.allowed_tools)
    discovered: list[McpDiscoveredTool] = []
    for raw in raw_tools:
        if not isinstance(raw, dict):
            continue
        t_name = str(raw.get("name") or "").strip()
        if not t_name:
            continue
        ro = _is_read_only_tool(raw)
        allowed = ro and (not allow_set or t_name in allow_set)
        discovered.append(
            McpDiscoveredTool(
                name=t_name,
                description=str(raw.get("description") or "")[:200],
                read_only=ro,
                allowed=allowed,
            )
        )
    await record_audit_event(
        services.store,
        action="mcp.registered",
        actor_id=principal.subject,
        actor_role=principal.role,
        target_type="mcp_server",
        target_id=clean_name,
        outcome="ok",
        details={"probe_only": True, "tool_count": len(discovered)},
    )
    return McpTestResponse(ok=True, server=clean_name, tools=discovered)

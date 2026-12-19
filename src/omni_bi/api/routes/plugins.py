"""`GET /v1/plugins` — discovered plugins, JSON schemas, and availability reasons."""

from __future__ import annotations

from fastapi import APIRouter

from omni_bi.api.deps import ServicesDep
from omni_bi.plugins.registry import PluginInfo

router = APIRouter(tags=["plugins"])


@router.get("/plugins", response_model=list[PluginInfo])
async def list_plugins(services: ServicesDep) -> list[PluginInfo]:
    return services.registry.describe()

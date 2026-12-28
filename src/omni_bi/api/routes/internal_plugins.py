"""Internal Core RPC endpoint streaming immutable SHA-256-verified plugin bundles to Harness."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response

from omni_bi.api.deps import ServicesDep
from omni_bi.plugins.bundle_importer import BundleValidationError, load_plugin_bundle
from omni_bi.security.principal_jwt import (
    InternalPrincipalDep,
    require_capability,
    require_principal_context,
)

router = APIRouter(
    tags=["internal-rpc"],
    dependencies=[Depends(require_principal_context)],
)


@router.get("/plugins/{plugin_id}/bundles/{bundle_sha256}")
async def download_internal_plugin_bundle(
    plugin_id: str,
    bundle_sha256: str,
    services: ServicesDep,
    principal: InternalPrincipalDep,
) -> Response:
    """Stream an immutable plugin tarball scoped to `principal.project_id` or `global`."""
    require_capability(principal, "research:run")
    record = await services.store.get_plugin(plugin_id)
    if record is None or (record.scope == "project" and record.project_id != principal.project_id):
        raise HTTPException(404, "plugin not found")
    history = record.manifest.raw_manifest.get("version_history")
    allowed_hashes = {record.active_sha256}
    if isinstance(history, list):
        for entry in history:
            if isinstance(entry, dict) and isinstance(entry.get("bundle_sha256"), str):
                allowed_hashes.add(entry["bundle_sha256"])
    if bundle_sha256 not in allowed_hashes:
        raise HTTPException(404, "bundle_sha256 not authorized for plugin")
    try:
        data = load_plugin_bundle(services.blobs, plugin_id, bundle_sha256)
    except FileNotFoundError as exc:
        raise HTTPException(404, "bundle not found in storage") from exc
    except BundleValidationError as exc:
        raise HTTPException(500, str(exc)) from exc
    return Response(
        content=data,
        media_type="application/gzip",
        headers={"X-Vernier-Bundle-SHA256": bundle_sha256},
    )

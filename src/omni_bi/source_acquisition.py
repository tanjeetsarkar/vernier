"""Translate public acquisition outcomes into project evidence or blocked-source records."""

from __future__ import annotations

import asyncio

import httpx

from omni_bi.acquisition_models import BlockedSource
from omni_bi.knowledge import make_document
from omni_bi.models import Document, new_id, utcnow
from omni_bi.net.acquisition import Acquired
from omni_bi.plugins.protocols import IngestResult, PluginContext


async def record_block(ctx: PluginContext, requested_url: str, result: Acquired) -> BlockedSource:
    reason = result.blocked
    if reason is None:
        raise ValueError("cannot record a successful acquisition as blocked")
    raw = await asyncio.to_thread(ctx.blobs.put_bytes, result.snapshot.body)
    return await ctx.store.save_blocked_source(
        BlockedSource(
            id=new_id("blocked"),
            project_id=ctx.project_id,
            original_url=str(httpx.URL(requested_url).copy_with(fragment=None)),
            url=result.snapshot.url,
            reason=reason,
            ui_state="paywall" if reason == "paywall" else "blocked",
            status_code=result.snapshot.status_code,
            metadata=result.metadata,
            snapshot_sha256=raw,
            attempted_at=utcnow(),
        )
    )


def block_message(block: BlockedSource) -> str:
    return (
        f"Public acquisition stopped ({block.reason.replace('_', ' ')}). "
        "Use a public primary source or attach a manual clip."
    )


async def blocked_ingest(ctx: PluginContext, url: str, result: Acquired) -> IngestResult:
    block = await record_block(ctx, url, result)
    return IngestResult(blocked_sources=[block], warnings=[block_message(block)])


async def acquired_document(ctx: PluginContext, result: Acquired, plugin: str) -> Document:
    if not result.text.strip():
        raise ValueError("no readable text in public page")
    snapshot = result.snapshot
    raw = await asyncio.to_thread(ctx.blobs.put_bytes, snapshot.body)
    secondary = (
        await asyncio.to_thread(ctx.blobs.put_bytes, result.secondary_snapshot.body)
        if result.secondary_snapshot is not None
        else None
    )
    return make_document(
        source_plugin=plugin,
        source_uri=snapshot.url,
        title=result.metadata.title or snapshot.url,
        content_md=result.text,
        metadata={
            **result.metadata.model_dump(exclude_none=True),
            "fetched_at": utcnow().isoformat(),
            "status_code": snapshot.status_code,
            "content_type": snapshot.content_type,
            "redirects": snapshot.redirects,
            "acquisition_method": result.method,
            "raw_blob": raw,
            **({"secondary_snapshot_sha256": secondary} if secondary else {}),
        },
    )

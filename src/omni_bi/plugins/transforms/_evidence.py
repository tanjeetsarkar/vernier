"""Small helpers for building bounded, citeable transform results."""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Iterator
from typing import Any

from pydantic import BaseModel, ConfigDict

from omni_bi.investigation_models import (
    EntityCandidate,
    EntityLink,
    EntitySchema,
    EpistemicStatus,
    RawSnapshot,
    SourceReliability,
    Statement,
    TransformResult,
)
from omni_bi.models import utcnow
from omni_bi.net.acquisition import Acquired, AcquisitionError
from omni_bi.net.egress import EgressError, FetchResult
from omni_bi.net.search import source_exception_outcome
from omni_bi.plugins.protocols import PluginContext
from omni_bi.source_acquisition import block_message, record_block


class StrictInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


def evidence_id(prefix: str, *parts: str) -> str:
    digest = hashlib.sha256(json.dumps(parts, ensure_ascii=True).encode()).hexdigest()
    return f"{prefix}_{digest[:32]}"


def obj(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def rows(value: object) -> Iterator[dict[str, Any]]:
    if isinstance(value, list):
        yield from (item for item in value if isinstance(item, dict))


def text(value: object, limit: int = 1000) -> str:
    if isinstance(value, str):
        return value.strip()[:limit]
    if type(value) in (int, float):
        return str(value)[:limit]
    return ""


class Evidence:
    def __init__(self, ctx: PluginContext) -> None:
        self.ctx = ctx
        self.result = TransformResult()
        self.now = utcnow()
        self._candidate_ids: set[str] = set()
        self._statement_ids: set[str] = set()
        self._link_ids: set[str] = set()

    def note(self, message: str, *, level: str = "warning") -> None:
        item = {"level": level, "text": message}
        if len(self.result.ui_messages) < 20 and item not in self.result.ui_messages:
            self.result.ui_messages.append(item)

    def web_allowed(self) -> bool:
        if not self.ctx.web_enabled:
            self.note("Public web access is not enabled for this transform.")
        return self.ctx.web_enabled

    def mark_failure(self, error: BaseException | None = None) -> None:
        if self.ctx.source_outcome != "blocked":
            self.ctx.source_outcome = source_exception_outcome(error) if error else "failure"

    def candidate(
        self,
        schema: EntitySchema,
        name: str,
        identifier: str,
        value: str,
        *,
        country: str | None = None,
    ) -> str:
        candidate_id = evidence_id("ent", self.ctx.project_id, schema, identifier, value)
        if candidate_id not in self._candidate_ids:
            self._candidate_ids.add(candidate_id)
            self.result.entities.append(
                EntityCandidate(
                    id=candidate_id,
                    schema_type=schema,
                    primary_name=text(name, 300) or value,
                    identifiers={identifier: value},
                    country=country,
                )
            )
        return candidate_id

    def statement(
        self,
        entity_id: str,
        prop: str,
        value: object,
        source: str,
        raw: RawSnapshot,
        *,
        reliability: SourceReliability = "B",
        confidence: int = 85,
        external: bool = True,
    ) -> str | None:
        claim = text(value, 3000)
        if not claim:
            return None
        statement_id = evidence_id(
            "stmt", self.ctx.project_id, entity_id, prop, claim, source, raw.sha256
        )
        if statement_id not in self._statement_ids:
            self._statement_ids.add(statement_id)
            self.result.statements.append(
                Statement(
                    id=statement_id,
                    entity_id=entity_id,
                    prop=prop,
                    value=claim,
                    source_dataset=source,
                    snapshot_sha256=raw.sha256,
                    confidence=confidence,
                    source_reliability=reliability,
                    first_seen=self.now,
                    last_seen=self.now,
                    external=external,
                )
            )
        return statement_id

    def link(
        self,
        source: str,
        target: str,
        relation: str,
        statements: list[str | None],
        *,
        status: EpistemicStatus,
        confidence: int,
    ) -> None:
        supporting = sorted({item for item in statements if item is not None})
        if source == target or not supporting:
            return
        link_id = evidence_id("lnk", self.ctx.project_id, source, target, relation)
        if link_id not in self._link_ids:
            self._link_ids.add(link_id)
            self.result.links.append(
                EntityLink(
                    id=link_id,
                    source_entity_id=source,
                    target_entity_id=target,
                    relation=relation,
                    epistemic_status=status,
                    statement_ids=supporting,
                    confidence=confidence,
                )
            )

    def add_snapshot(self, raw: RawSnapshot) -> RawSnapshot:
        if raw not in self.result.raw_snapshots:
            self.result.raw_snapshots.append(raw)
        return raw

    async def capture(self, fetched: FetchResult, *, public_url: str | None = None) -> RawSnapshot:
        digest = await asyncio.to_thread(self.ctx.blobs.put_bytes, fetched.body)
        return self.add_snapshot(
            RawSnapshot(
                sha256=digest,
                url=public_url if public_url is not None else fetched.url,
                status=fetched.status_code,
                mime=fetched.content_type,
            )
        )

    async def blocked(self, requested_url: str, outcome: Acquired) -> None:
        block = await record_block(self.ctx, requested_url, outcome)
        if block.id not in self.result.blocked_source_ids:
            self.result.blocked_source_ids.append(block.id)
        self.add_snapshot(
            RawSnapshot(
                sha256=block.snapshot_sha256,
                url=outcome.snapshot.url,
                status=outcome.snapshot.status_code,
                mime=outcome.snapshot.content_type,
            )
        )
        self.note(block_message(block))

    async def decode_json(
        self, fetched: FetchResult, source: str, *, public_url: str | None = None
    ) -> tuple[object, RawSnapshot] | None:
        raw = await self.capture(fetched, public_url=public_url)
        try:
            return json.loads(fetched.body), raw
        except (ValueError, RecursionError):
            self.mark_failure()
            self.note(f"{source} did not return readable JSON.")
            return None

    async def public_json(self, url: str, source: str) -> tuple[object, RawSnapshot] | None:
        try:
            outcome = await self.ctx.acquisition.acquire(url, kind="api")
        except (AcquisitionError, EgressError) as exc:
            self.mark_failure(exc)
            self.note(f"{source} could not be acquired.")
            return None
        if outcome.blocked is not None:
            await self.blocked(url, outcome)
            return None
        return await self.decode_json(outcome.snapshot, source)

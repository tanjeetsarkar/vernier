"""Run bounded jobs, pass results through resolution, and persist resumable progress."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from collections.abc import AsyncIterator, Callable
from datetime import datetime, timedelta
from time import monotonic
from typing import TYPE_CHECKING

from pydantic import BaseModel, ValidationError

from omni_bi.investigation.resolver import (
    CandidateMatch,
    NameBlocker,
    identity_keys,
    normalized,
    resolve_candidates,
)
from omni_bi.investigation.store import InvestigationStore
from omni_bi.investigation_models import (
    CanonicalEntity,
    EntityCandidate,
    EntityFields,
    ResolutionJudgement,
    TransformEvent,
    TransformJob,
    TransformRequest,
    TransformResult,
)
from omni_bi.models import new_id, utcnow
from omni_bi.net.search import source_exception_outcome
from omni_bi.redact import redact_text
from omni_bi.store.base import ProjectConflictError, SourceNotFoundError
from omni_bi.telemetry import SourceOutcome, named_source_key, observe_source_call, rank_sources

if TYPE_CHECKING:
    from omni_bi.plugins.protocols import PluginContext, Transform
    from omni_bi.plugins.registry import PluginInfo
    from omni_bi.services import Services

log = logging.getLogger(__name__)
MAX_PENDING = 24
MAX_PARALLEL = 3
_CACHE_SEED = "__vernier_seed__"


def _hash(*parts: object) -> str:
    raw = json.dumps(parts, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(raw.encode()).hexdigest()


def _replace_seed(result: TransformResult, old_id: str, new_id: str) -> TransformResult:
    output = result.model_copy(deep=True)
    for candidate in output.entities:
        if candidate.id == old_id:
            candidate.id = new_id
    for statement in output.statements:
        if statement.entity_id == old_id:
            statement.entity_id = new_id
    for link in output.links:
        if link.source_entity_id == old_id:
            link.source_entity_id = new_id
        if link.target_entity_id == old_id:
            link.target_entity_id = new_id
    return output


def _namespaced(
    project_id: str, plugin: str, seed_id: str, raw: TransformResult
) -> TransformResult:
    if len({part.id for part in raw.entities}) != len(raw.entities):
        raise ValueError("transform returned duplicate candidate IDs")
    result = raw.model_copy(deep=True)
    entity_ids = {
        item.id: (
            seed_id if item.id == seed_id else f"ent_{_hash(project_id, plugin, item.id)[:32]}"
        )
        for item in result.entities
    }
    for item in result.entities:
        item.id = entity_ids[item.id]
    for statement in result.statements:
        statement.entity_id = entity_ids.get(statement.entity_id, statement.entity_id)
    evidence_ids: dict[str, str] = {}
    for statement in result.statements:
        if statement.id in evidence_ids:
            raise ValueError("transform returned duplicate statement IDs")
        key = _hash(
            project_id,
            plugin,
            statement.entity_id,
            statement.prop,
            statement.value,
            statement.source_dataset,
            statement.snapshot_sha256,
        )
        evidence_ids[statement.id] = f"stmt_{key[:32]}"
        statement.id = evidence_ids[statement.id]
    for link in result.links:
        link.source_entity_id = entity_ids.get(link.source_entity_id, link.source_entity_id)
        link.target_entity_id = entity_ids.get(link.target_entity_id, link.target_entity_id)
        link.statement_ids = [evidence_ids.get(key, key) for key in link.statement_ids]
        key = _hash(
            project_id,
            plugin,
            link.source_entity_id,
            link.target_entity_id,
            link.relation,
            link.statement_ids,
            link.start_date,
            link.end_date,
        )
        link.id = f"lnk_{key[:32]}"
    return result


class InvestigationManager:
    def __init__(
        self,
        services: Services,
        store: InvestigationStore,
        block: NameBlocker,
        *,
        clock: Callable[[], datetime] = utcnow,
    ) -> None:
        self.services = services
        self.store = store
        self._block = block
        self._clock = clock
        self._workers = asyncio.Semaphore(MAX_PARALLEL)
        self._writes = asyncio.Lock()
        self._submit = asyncio.Lock()
        self._tasks: set[asyncio.Task[None]] = set()

    async def require_entity(self, project_id: str, entity_id: str) -> CanonicalEntity:
        item = await self.store.get_entity(project_id, entity_id)
        if item is None:
            raise SourceNotFoundError("investigation entity not found in project")
        return item

    async def find_candidates(self, project_id: str, entity_id: str) -> list[CandidateMatch]:
        entity = await self.require_entity(project_id, entity_id)
        existing, judgements = await self.store.resolution_inputs(project_id)
        return await resolve_candidates(entity, list(existing), judgements, self._block)

    async def recommend_transforms(self, project_id: str, entity_id: str) -> list[PluginInfo]:
        entity = await self.require_entity(project_id, entity_id)
        web = await self.services.web_policy()
        candidates = [
            plugin
            for plugin in self.services.registry.describe()
            if plugin.category == "transform"
            and entity.schema_type in plugin.input_schemas
            and plugin.available
            and (not plugin.uses_web or web.fetch_effective)
        ]
        rows = await self.services.store.list_source_telemetry(project_id)
        return rank_sources(
            candidates,
            rows,
            lambda plugin: named_source_key("plugin", plugin.name),
            entity_type=entity.schema_type,
        )

    async def create_entity(self, project_id: str, fields: EntityFields) -> CanonicalEntity:
        candidate = EntityCandidate(id=new_id("ent"), **fields.model_dump())
        await self.apply_evidence(project_id, TransformResult(entities=[candidate]))
        return await self.require_entity(project_id, candidate.id)

    async def apply_evidence(self, project_id: str, result: TransformResult) -> TransformResult:
        blobs = {
            *(snapshot.sha256 for snapshot in result.raw_snapshots),
            *(part.snapshot_sha256 for part in result.statements if part.snapshot_sha256),
        }
        if blobs and not await asyncio.to_thread(
            lambda: all(self.services.blobs.exists(blob) for blob in blobs)
        ):
            raise ValueError("transform references a missing evidence snapshot")
        async with self._writes:
            proposals: list[ResolutionJudgement] = []
            if result.entities:
                current, prior = await self.store.resolution_inputs(project_id)
                existing: list[EntityCandidate] = list(current)
                for entity in result.entities:
                    matches = await resolve_candidates(
                        entity, existing, prior + proposals, self._block
                    )
                    proposals.extend(
                        ResolutionJudgement(
                            entity_a=entity.id,
                            entity_b=match.entity_id,
                            decision="POSITIVE",
                            decided_at=self._clock(),
                            reason=match.reason,
                            automatic=True,
                        )
                        for match in matches
                        if match.automatic
                    )
                    existing = [item for item in existing if item.id != entity.id] + [entity]
            return await self.store.write_evidence(project_id, result, proposals)

    async def enqueue(self, project_id: str, request: TransformRequest) -> TransformJob:
        await self.services.require_project(project_id, active=True)
        entity = await self.require_entity(project_id, request.entity_id)
        plugin = self.services.registry.transforms.get(request.plugin_name)
        if plugin is None:
            raise SourceNotFoundError("unknown transform")
        if entity.schema_type not in plugin.input_schemas:
            raise ValueError("transform does not support this entity type")
        if reason := self.services.registry.availability(plugin):
            raise ProjectConflictError(reason)
        if plugin.uses_web and not (await self.services.web_policy()).fetch_effective:
            raise ProjectConflictError("public web access is not enabled for this workspace")
        try:
            params = plugin.InputSchema.model_validate(request.params)
        except ValidationError as exc:
            raise ValueError(redact_text(str(exc))) from exc
        job = TransformJob(
            id=new_id("job"),
            project_id=project_id,
            entity_id=entity.id,
            plugin_name=plugin.name,
            params_hash=_hash(params.model_dump(mode="json")),
            status="queued",
            started_at=self._clock(),
        )
        async with self._submit:
            if len(self._tasks) >= MAX_PENDING:
                raise ProjectConflictError("the transform queue is full")
            await self.store.add_transform_job(job)
            task = asyncio.create_task(self._run(job, entity, plugin, params), name=job.id)
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
        return job

    async def _run(
        self, job: TransformJob, entity: CanonicalEntity, plugin: Transform, params: BaseModel
    ) -> None:
        try:
            async with self._workers:
                running = job.model_copy(update={"status": "running", "started_at": self._clock()})
                if not await self.store.transition_transform_job(running, "queued"):
                    return
                job = running
                async with asyncio.timeout(self.services.settings.tool_timeout_seconds):
                    await self._execute(job, entity, plugin, params)
        except asyncio.CancelledError:
            await self._fail(job, "transform was cancelled during server shutdown")
            raise
        except TimeoutError:
            await self._fail(job, "transform timed out")
        except (ValueError, SourceNotFoundError) as exc:
            await self._fail(job, redact_text(str(exc)))
        except Exception as exc:
            log.error("Transform %s failed with %s", plugin.name, type(exc).__name__)
            await self._fail(job, "transform failed; see the server log")

    async def _execute(
        self, job: TransformJob, entity: CanonicalEntity, plugin: Transform, params: BaseModel
    ) -> None:
        project = await self.services.require_project(job.project_id, active=True)
        policy = await self.services.web_policy()
        if plugin.uses_web and not policy.fetch_effective:
            raise ProjectConflictError("public web access was disabled")
        ctx = self.services.context(
            project_id=job.project_id,
            web=policy,
            include_global_knowledge=project.include_global_knowledge,
        )
        if plugin.uses_web:
            for dataset in await ctx.store.list_datasets(project_id=job.project_id):
                ctx.private_terms.add(dataset.name)
                ctx.private_terms.update(column.name for column in dataset.columns)
        if entity.source_document_id and not await ctx.store.get_document(
            entity.source_document_id, project_id=job.project_id
        ):
            raise SourceNotFoundError("entity source document is no longer linked")
        identity = sorted(
            (kind, country, value) for (kind, country), value in identity_keys(entity).items()
        )
        identity_disambiguator = (
            entity.id if entity.schema_type == "Person" and not identity else None
        )
        cache_key = _hash(
            job.project_id,
            plugin.name,
            plugin.version,
            entity.schema_type,
            normalized(entity.primary_name),
            entity.country,
            identity,
            sorted((key.lower(), value.strip()) for key, value in entity.identifiers.items()),
            identity_disambiguator,
            entity.source_document_id,
            job.params_hash,
        )
        cached = await self.store.get_transform_cached(cache_key, self._clock())
        if cached is not None:
            raw = _replace_seed(cached, _CACHE_SEED, entity.id)
            outcome: SourceOutcome = "success"
        else:
            raw, outcome = await self._invoke_transform(ctx, job, entity, plugin, params)
        result = await self.apply_evidence(
            job.project_id, _namespaced(job.project_id, plugin.name, entity.id, raw)
        )
        if cached is None and outcome == "success" and plugin.cache_ttl_seconds > 0:
            now = self._clock()
            await self.store.save_transform_cached(
                cache_key,
                _replace_seed(raw, entity.id, _CACHE_SEED),
                now,
                now + timedelta(seconds=plugin.cache_ttl_seconds),
            )
        await self.store.transition_transform_job(
            job.model_copy(
                update={
                    "status": "completed",
                    "finished_at": self._clock(),
                    "result": result,
                    "result_count": len(result.entities)
                    + len(result.statements)
                    + len(result.links),
                    "cache_hit": cached is not None,
                }
            ),
            "running",
        )

    async def _invoke_transform(
        self,
        ctx: PluginContext,
        job: TransformJob,
        entity: CanonicalEntity,
        plugin: Transform,
        params: BaseModel,
    ) -> tuple[TransformResult, SourceOutcome]:
        started = monotonic()
        outcome: SourceOutcome = "failure"
        try:
            output = await plugin.run(ctx, entity, params)
            raw = TransformResult.model_validate(output.model_dump(mode="python"))
            for blocked_id in raw.blocked_source_ids:
                if await ctx.store.get_blocked_source(job.project_id, blocked_id) is None:
                    raise SourceNotFoundError(
                        "transform referenced a blocked source outside the project"
                    )
            if raw.blocked_source_ids or ctx.source_outcome == "blocked":
                outcome = "blocked"
            elif ctx.source_outcome != "failure" or raw.statements or raw.entities or raw.links:
                outcome = "success"
            return raw, outcome
        except Exception as exc:
            outcome = source_exception_outcome(exc)
            raise
        finally:
            await observe_source_call(
                ctx.telemetry,
                job.project_id,
                named_source_key("plugin", plugin.name),
                outcome,
                started,
                entity_type=entity.schema_type,
                observation_id=job.id,
            )

    async def _fail(self, job: TransformJob, error: str) -> None:
        await self.store.transition_transform_job(
            job.model_copy(
                update={
                    "status": "failed",
                    "error": error,
                    "finished_at": self._clock(),
                }
            ),
            job.status,
        )

    async def require_job(self, project_id: str, job_id: str) -> TransformJob:
        job = await self.store.get_transform_job(project_id, job_id)
        if job is None:
            raise SourceNotFoundError("transform job not found in project")
        return job

    async def events(self, job: TransformJob, after: int) -> AsyncIterator[TransformEvent | None]:
        now = asyncio.get_running_loop().time
        heartbeat = now() + 10
        while True:
            for event in await self.store.list_transform_events(job.id, after):
                after = event.seq
                yield event
                if event.job.status in {"completed", "failed"}:
                    return
            current = await self.require_job(job.project_id, job.id)
            if current.status in {
                "completed",
                "failed",
            } and not await self.store.list_transform_events(job.id, after):
                return
            if now() >= heartbeat:
                yield None
                heartbeat = now() + 10
            await asyncio.sleep(0.25)

    async def shutdown(self) -> None:
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        await self.store.recover_transform_jobs()

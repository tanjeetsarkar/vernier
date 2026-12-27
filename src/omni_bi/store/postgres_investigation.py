"""PostgreSQL transactional project-scoped investigation graph, statements, and judgements."""

from __future__ import annotations

from datetime import datetime

import asyncpg

from omni_bi.acquisition_models import BlockedSource
from omni_bi.investigation.resolver import ResolutionGraph, apply_contradictions
from omni_bi.investigation_models import (
    CanonicalEntity,
    CanvasNode,
    CanvasPatch,
    CanvasView,
    EntityCandidate,
    EntityLink,
    ResolutionJudgement,
    Statement,
    TransformResult,
)
from omni_bi.models import utcnow
from omni_bi.store.base import ProjectConflictError, SourceNotFoundError
from omni_bi.store.postgres_base import PostgresBase, pg_require_project, row_count

MAX_PROJECT_ENTITIES = 2000


async def pg_write_candidate(
    conn: asyncpg.Connection, project_id: str, candidate: EntityCandidate
) -> CanonicalEntity:
    now = utcnow()
    existing_payload = await conn.fetchval(
        "SELECT payload FROM canonical_entities WHERE id=$1", candidate.id
    )
    entity = (
        CanonicalEntity.model_validate_json(existing_payload)
        if existing_payload is not None
        else CanonicalEntity(**candidate.model_dump(), created_at=now, updated_at=now)
    )
    if existing_payload is None:
        await conn.execute(
            "INSERT INTO canonical_entities (id, schema_type, payload) VALUES ($1,$2,$3)",
            entity.id,
            entity.schema_type,
            entity.model_dump_json(),
        )
    await conn.execute(
        "INSERT INTO project_entities (project_id, entity_id, linked_at) "
        "VALUES ($1,$2,$3) ON CONFLICT DO NOTHING",
        project_id,
        entity.id,
        now.isoformat(),
    )
    node = CanvasNode(project_id=project_id, entity_id=entity.id, node_kind=entity.schema_type)
    await conn.execute(
        "INSERT INTO canvas_nodes (project_id, entity_id, payload) "
        "VALUES ($1,$2,$3) ON CONFLICT DO NOTHING",
        project_id,
        entity.id,
        node.model_dump_json(),
    )
    return entity


async def pg_link_blocked_node(conn: asyncpg.Connection, source: BlockedSource) -> None:
    entity = await pg_write_candidate(
        conn,
        source.project_id,
        EntityCandidate(
            id=source.id,
            schema_type="Document",
            primary_name=(source.metadata.title or source.url)[:300],
        ),
    )
    payload = await conn.fetchval(
        "SELECT payload FROM canvas_nodes WHERE project_id=$1 AND entity_id=$2",
        source.project_id,
        entity.id,
    )
    node = CanvasNode.model_validate_json(payload)
    node.ui_state = source.ui_state
    node.ui_meta = {
        "url": source.original_url,
        "reason": source.reason,
        "blocked_source_id": source.id,
        "clip_sha256": source.clip_sha256,
        "resolved_document_id": source.resolved_document_id,
        "primary_source_pivots": source.primary_source_pivots,
    }
    await conn.execute(
        "UPDATE canvas_nodes SET payload=$1 WHERE project_id=$2 AND entity_id=$3",
        node.model_dump_json(),
        node.project_id,
        node.entity_id,
    )
    if source.resolved_document_id is not None:
        entity.source_document_id = source.resolved_document_id
        entity.updated_at = utcnow()
        await conn.execute(
            "UPDATE canonical_entities SET payload=$1 WHERE id=$2",
            entity.model_dump_json(),
            entity.id,
        )


async def _entities(conn: asyncpg.Connection, project_id: str) -> list[CanonicalEntity]:
    rows = await conn.fetch(
        """SELECT e.payload FROM canonical_entities e
           JOIN project_entities p ON e.id=p.entity_id
           WHERE p.project_id=$1 ORDER BY p.linked_at, e.id""",
        project_id,
    )
    return [CanonicalEntity.model_validate_json(r["payload"]) for r in rows]


async def _judgements(conn: asyncpg.Connection, project_id: str) -> list[ResolutionJudgement]:
    rows = await conn.fetch(
        "SELECT payload FROM resolution_judgements WHERE project_id=$1 ORDER BY entity_a, entity_b",
        project_id,
    )
    return [ResolutionJudgement.model_validate_json(r["payload"]) for r in rows]


async def _statements(conn: asyncpg.Connection, project_id: str) -> list[Statement]:
    rows = await conn.fetch(
        "SELECT payload FROM statements WHERE project_id=$1 ORDER BY entity_id, prop, id",
        project_id,
    )
    return [Statement.model_validate_json(r["payload"]) for r in rows]


async def _get_entity(
    conn: asyncpg.Connection, project_id: str, entity_id: str
) -> CanonicalEntity | None:
    payload = await conn.fetchval(
        """SELECT e.payload FROM canonical_entities e JOIN project_entities p ON e.id=p.entity_id
           WHERE p.project_id=$1 AND e.id=$2""",
        project_id,
        entity_id,
    )
    return CanonicalEntity.model_validate_json(payload) if payload is not None else None


async def _record_judgement(
    conn: asyncpg.Connection, project_id: str, judgement: ResolutionJudgement
) -> bool:
    a, b = sorted((judgement.entity_a, judgement.entity_b))
    if a == b:
        raise ProjectConflictError("choose two different entities")
    left = await _get_entity(conn, project_id, a)
    right = await _get_entity(conn, project_id, b)
    if left is None or right is None:
        raise SourceNotFoundError("investigation entity not found in project")
    if left.schema_type != right.schema_type:
        raise ProjectConflictError("resolution requires two entities of the same type")
    records = await _judgements(conn, project_id)
    if judgement.automatic and any((e.entity_a, e.entity_b) == (a, b) for e in records):
        return False
    graph = ResolutionGraph(records)
    if judgement.decision == "POSITIVE" and not graph.can_join(a, b):
        if judgement.automatic:
            return False
        raise ProjectConflictError("a negative judgement separates these resolution groups")
    if judgement.decision == "NEGATIVE":
        others = [e for e in records if (e.entity_a, e.entity_b) != (a, b)]
        if ResolutionGraph(others).root(a) == ResolutionGraph(others).root(b):
            raise ProjectConflictError("remove the conflicting positive resolution path first")
    await conn.execute(
        """INSERT INTO resolution_judgements (project_id, entity_a, entity_b, payload)
           VALUES ($1,$2,$3,$4)
           ON CONFLICT(project_id, entity_a, entity_b) DO UPDATE SET payload=EXCLUDED.payload""",
        project_id,
        a,
        b,
        judgement.model_copy(update={"entity_a": a, "entity_b": b}).model_dump_json(),
    )
    return True


class PostgresInvestigationMixin(PostgresBase):
    async def get_entity(self, project_id: str, entity_id: str) -> CanonicalEntity | None:
        async with self._acquire() as conn:
            return await _get_entity(conn, project_id, entity_id)

    async def resolution_inputs(
        self, project_id: str
    ) -> tuple[list[CanonicalEntity], list[ResolutionJudgement]]:
        async with self._acquire() as conn:
            return await _entities(conn, project_id), await _judgements(conn, project_id)

    async def write_evidence(
        self, project_id: str, result: TransformResult, proposals: list[ResolutionJudgement]
    ) -> TransformResult:
        async with self._tx() as conn:
            await pg_require_project(conn, project_id, active=True)
            count = int(
                await conn.fetchval(
                    "SELECT count(*) FROM project_entities WHERE project_id=$1", project_id
                )
                or 0
            )
            out = result.model_copy(deep=True)
            seen: set[str] = set()
            entities: list[EntityCandidate] = []
            for candidate in result.entities:
                if candidate.id in seen:
                    raise ProjectConflictError("duplicate transform entity ID")
                seen.add(candidate.id)
                if candidate.source_document_id:
                    found_doc = await conn.fetchval(
                        "SELECT 1 FROM project_sources "
                        "WHERE project_id=$1 AND source_id=$2 AND source_kind='document'",
                        project_id,
                        candidate.source_document_id,
                    )
                    if not found_doc:
                        raise SourceNotFoundError("source document is not linked to the project")
                existing = await _get_entity(conn, project_id, candidate.id)
                if existing is None:
                    if count >= MAX_PROJECT_ENTITIES:
                        raise ProjectConflictError("project exceeds the investigation entity limit")
                    count += 1
                    other = await conn.fetchval(
                        "SELECT 1 FROM canonical_entities WHERE id=$1", candidate.id
                    )
                    if other:
                        raise ProjectConflictError("entity ID belongs to another project")
                entity = await pg_write_candidate(conn, project_id, candidate)
                if entity.schema_type != candidate.schema_type:
                    raise ProjectConflictError("existing entity has a different type")
                entities.append(
                    EntityCandidate.model_validate(
                        entity.model_dump(include=set(EntityCandidate.model_fields))
                    )
                )
            out.entities = entities
            for statement in out.statements:
                if await _get_entity(conn, project_id, statement.entity_id) is None:
                    raise SourceNotFoundError("statement entity not found in project")
                prior = await conn.fetchval(
                    "SELECT payload FROM statements WHERE project_id=$1 AND id=$2",
                    project_id,
                    statement.id,
                )
                if prior is not None:
                    previous = Statement.model_validate_json(prior)
                    if (
                        previous.entity_id,
                        previous.prop,
                        previous.value,
                        previous.snapshot_sha256,
                    ) != (
                        statement.entity_id,
                        statement.prop,
                        statement.value,
                        statement.snapshot_sha256,
                    ):
                        raise ProjectConflictError(
                            "statement ID already references different evidence"
                        )
                    statement.first_seen = min(statement.first_seen, previous.first_seen)
                    statement.last_seen = max(statement.last_seen, previous.last_seen)
                await conn.execute(
                    """INSERT INTO statements (project_id, id, entity_id, prop, payload)
                       VALUES ($1,$2,$3,$4,$5)
                       ON CONFLICT(project_id, id) DO UPDATE SET payload=EXCLUDED.payload""",
                    project_id,
                    statement.id,
                    statement.entity_id,
                    statement.prop,
                    statement.model_dump_json(),
                )
            for link in out.links:
                for key in (link.source_entity_id, link.target_entity_id):
                    if await _get_entity(conn, project_id, key) is None:
                        raise SourceNotFoundError("linked entity not found in project")
                for statement_id in link.statement_ids:
                    found_st = await conn.fetchval(
                        "SELECT 1 FROM statements WHERE project_id=$1 AND id=$2",
                        project_id,
                        statement_id,
                    )
                    if not found_st:
                        raise SourceNotFoundError("link references an unobserved statement")
                await conn.execute(
                    "INSERT INTO entity_links "
                    "(project_id, id, source_entity_id, target_entity_id, payload) "
                    "VALUES ($1,$2,$3,$4,$5) ON CONFLICT(project_id, id) DO NOTHING",
                    project_id,
                    link.id,
                    link.source_entity_id,
                    link.target_entity_id,
                    link.model_dump_json(),
                )
            for proposal in proposals:
                await _record_judgement(conn, project_id, proposal)
            return out

    async def read_canvas(self, project_id: str) -> CanvasView:
        async with self._acquire() as conn:
            entities = await _entities(conn, project_id)
            judgements = await _judgements(conn, project_id)
            graph = ResolutionGraph(judgements)
            evidence = await _statements(conn, project_id)
            dates: dict[str, datetime] = {}
            for item in evidence:
                dates[item.entity_id] = min(
                    dates.get(item.entity_id, item.first_seen), item.first_seen
                )
            contested = {
                s.entity_id
                for s in apply_contradictions(evidence, graph)
                if s.opinion_state == "contested"
            }
            link_rows = await conn.fetch(
                "SELECT payload FROM entity_links WHERE project_id=$1 ORDER BY id", project_id
            )
            node_rows = await conn.fetch(
                "SELECT payload FROM canvas_nodes WHERE project_id=$1 ORDER BY entity_id",
                project_id,
            )
        return CanvasView(
            nodes=[CanvasNode.model_validate_json(r["payload"]) for r in node_rows],
            entities=entities,
            judgements=judgements,
            links=[EntityLink.model_validate_json(r["payload"]) for r in link_rows],
            contested_entity_ids=sorted(contested),
            resolution_groups={e.id: graph.root(e.id) for e in entities},
            evidence_dates=dates,
        )

    async def patch_canvas(self, project_id: str, patch: CanvasPatch) -> None:
        async with self._tx() as conn:
            await pg_require_project(conn, project_id, active=True)
            node_rows = await conn.fetch(
                "SELECT payload FROM canvas_nodes WHERE project_id=$1 ORDER BY entity_id",
                project_id,
            )
            nodes = {
                n.entity_id: n
                for n in (CanvasNode.model_validate_json(r["payload"]) for r in node_rows)
            }
            for value in patch.nodes:
                if not (node := nodes.get(value.entity_id)):
                    raise SourceNotFoundError("board node not found in project")
                changes = value.model_dump(exclude_unset=True, exclude={"entity_id"})
                for key in ("x", "y", "pinned", "collapsed"):
                    if changes.get(key) is None:
                        changes.pop(key, None)
                group = changes.get("group_id")
                if group is not None and (group not in nodes or group == value.entity_id):
                    raise ProjectConflictError("invalid node group")
                nodes[value.entity_id] = node.model_copy(update=changes)
            for node in nodes.values():
                seen = {node.entity_id}
                current = node.group_id
                while current is not None:
                    if current in seen:
                        raise ProjectConflictError("canvas groups cannot form a cycle")
                    seen.add(current)
                    current = nodes[current].group_id
            for value in patch.nodes:
                updated = nodes[value.entity_id]
                await conn.execute(
                    "UPDATE canvas_nodes SET payload=$1 WHERE project_id=$2 AND entity_id=$3",
                    updated.model_dump_json(),
                    updated.project_id,
                    updated.entity_id,
                )

    async def read_statements(self, project_id: str, entity_id: str) -> list[Statement]:
        async with self._acquire() as conn:
            if await _get_entity(conn, project_id, entity_id) is None:
                raise SourceNotFoundError("investigation entity not found in project")
            graph = ResolutionGraph(await _judgements(conn, project_id))
            evidence = await _statements(conn, project_id)
        return [
            item
            for item in apply_contradictions(evidence, graph)
            if graph.root(item.entity_id) == graph.root(entity_id)
        ]

    async def set_judgement(self, project_id: str, judgement: ResolutionJudgement) -> None:
        async with self._tx() as conn:
            await pg_require_project(conn, project_id, active=True)
            await _record_judgement(conn, project_id, judgement)

    async def delete_judgement(self, project_id: str, a: str, b: str) -> bool:
        async with self._tx() as conn:
            await pg_require_project(conn, project_id, active=True)
            tag = await conn.execute(
                "DELETE FROM resolution_judgements "
                "WHERE project_id=$1 AND entity_a=$2 AND entity_b=$3",
                project_id,
                *sorted((a, b)),
            )
        return row_count(tag) != 0

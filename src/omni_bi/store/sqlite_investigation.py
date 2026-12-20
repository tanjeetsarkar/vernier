"""Transactional project-scoped graph, layout, source statements, and reversible judgements."""

from __future__ import annotations

import sqlite3
from datetime import datetime

from omni_bi.investigation.resolver import ResolutionGraph, apply_contradictions
from omni_bi.investigation_models import (
    CanonicalEntity,
    CanvasPatch,
    CanvasView,
    EntityCandidate,
    EntityLink,
    ResolutionJudgement,
    Statement,
    TransformResult,
)
from omni_bi.store.base import ProjectConflictError, SourceNotFoundError
from omni_bi.store.sqlite_base import SQLiteBase
from omni_bi.store.sqlite_investigation_schema import read_nodes, write_candidate, write_node
from omni_bi.store.sqlite_project_schema import require_project

MAX_PROJECT_ENTITIES = 2000


def _entities(conn: sqlite3.Connection, project_id: str) -> list[CanonicalEntity]:
    rows = conn.execute(
        """SELECT e.payload FROM canonical_entities e
           JOIN project_entities p ON e.id=p.entity_id WHERE p.project_id=? ORDER BY p.linked_at,e.id""",
        (project_id,),
    )
    return [CanonicalEntity.model_validate_json(row["payload"]) for row in rows]


def _judgements(conn: sqlite3.Connection, project_id: str) -> list[ResolutionJudgement]:
    rows = conn.execute(
        "SELECT payload FROM resolution_judgements WHERE project_id=? ORDER BY entity_a,entity_b",
        (project_id,),
    )
    return [ResolutionJudgement.model_validate_json(row["payload"]) for row in rows]


def _statements(conn: sqlite3.Connection, project_id: str) -> list[Statement]:
    rows = conn.execute(
        "SELECT payload FROM statements WHERE project_id=? ORDER BY entity_id,prop,id",
        (project_id,),
    )
    return [Statement.model_validate_json(row["payload"]) for row in rows]


def _get_entity(
    conn: sqlite3.Connection, project_id: str, entity_id: str
) -> CanonicalEntity | None:
    row = conn.execute(
        """SELECT e.payload FROM canonical_entities e JOIN project_entities p ON e.id=p.entity_id
           WHERE p.project_id=? AND e.id=?""",
        (project_id, entity_id),
    ).fetchone()
    return CanonicalEntity.model_validate_json(row["payload"]) if row else None


def _record_judgement(
    conn: sqlite3.Connection, project_id: str, judgement: ResolutionJudgement
) -> bool:
    a, b = sorted((judgement.entity_a, judgement.entity_b))
    if a == b:
        raise ProjectConflictError("choose two different entities")
    left, right = _get_entity(conn, project_id, a), _get_entity(conn, project_id, b)
    if left is None or right is None:
        raise SourceNotFoundError("investigation entity not found in project")
    if left.schema_type != right.schema_type:
        raise ProjectConflictError("resolution requires two entities of the same type")
    records = _judgements(conn, project_id)
    if judgement.automatic and any((entry.entity_a, entry.entity_b) == (a, b) for entry in records):
        return False
    graph = ResolutionGraph(records)
    if judgement.decision == "POSITIVE" and not graph.can_join(a, b):
        if judgement.automatic:
            return False
        raise ProjectConflictError("a negative judgement separates these resolution groups")
    if judgement.decision == "NEGATIVE":
        others = [entry for entry in records if (entry.entity_a, entry.entity_b) != (a, b)]
        remaining = ResolutionGraph(others)
        if remaining.root(a) == remaining.root(b):
            raise ProjectConflictError("remove the conflicting positive resolution path first")
    conn.execute(
        """INSERT INTO resolution_judgements VALUES(?,?,?,?)
           ON CONFLICT(project_id,entity_a,entity_b) DO UPDATE SET payload=excluded.payload""",
        (
            project_id,
            a,
            b,
            judgement.model_copy(update={"entity_a": a, "entity_b": b}).model_dump_json(),
        ),
    )
    return True


class InvestigationMixin(SQLiteBase):
    async def get_entity(self, project_id: str, entity_id: str) -> CanonicalEntity | None:
        return await self._call(_get_entity, self._conn, project_id, entity_id)

    async def resolution_inputs(
        self, project_id: str
    ) -> tuple[list[CanonicalEntity], list[ResolutionJudgement]]:
        def load() -> tuple[list[CanonicalEntity], list[ResolutionJudgement]]:
            return _entities(self._conn, project_id), _judgements(self._conn, project_id)

        return await self._call(load)

    async def write_evidence(
        self, project_id: str, result: TransformResult, proposals: list[ResolutionJudgement]
    ) -> TransformResult:
        def work(conn: sqlite3.Connection) -> TransformResult:
            require_project(conn, project_id, active=True)
            count = conn.execute(
                "SELECT count(*) FROM project_entities WHERE project_id=?", (project_id,)
            ).fetchone()[0]
            out = result.model_copy(deep=True)
            seen: set[str] = set()
            entities: list[EntityCandidate] = []
            for candidate in result.entities:
                if candidate.id in seen:
                    raise ProjectConflictError("duplicate transform entity ID")
                seen.add(candidate.id)
                if (
                    candidate.source_document_id
                    and not conn.execute(
                        """SELECT 1 FROM project_sources
                       WHERE project_id=? AND source_id=? AND source_kind='document'""",
                        (project_id, candidate.source_document_id),
                    ).fetchone()
                ):
                    raise SourceNotFoundError("source document is not linked to the project")
                existing = _get_entity(conn, project_id, candidate.id)
                if existing is None:
                    if count >= MAX_PROJECT_ENTITIES:
                        raise ProjectConflictError("project exceeds the investigation entity limit")
                    count += 1
                    if conn.execute(
                        "SELECT 1 FROM canonical_entities WHERE id=?", (candidate.id,)
                    ).fetchone():
                        raise ProjectConflictError("entity ID belongs to another project")
                entity = write_candidate(conn, project_id, candidate)
                if entity.schema_type != candidate.schema_type:
                    raise ProjectConflictError("existing entity has a different type")
                entities.append(
                    EntityCandidate.model_validate(
                        entity.model_dump(include=set(EntityCandidate.model_fields))
                    )
                )
            out.entities = entities
            for statement in out.statements:
                if _get_entity(conn, project_id, statement.entity_id) is None:
                    raise SourceNotFoundError("statement entity not found in project")
                prior = conn.execute(
                    "SELECT payload FROM statements WHERE project_id=? AND id=?",
                    (project_id, statement.id),
                ).fetchone()
                if prior:
                    previous = Statement.model_validate_json(prior["payload"])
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
                conn.execute(
                    """INSERT INTO statements VALUES(?,?,?,?,?)
                       ON CONFLICT(project_id,id) DO UPDATE SET payload=excluded.payload""",
                    (
                        project_id,
                        statement.id,
                        statement.entity_id,
                        statement.prop,
                        statement.model_dump_json(),
                    ),
                )
            for link in out.links:
                for key in (link.source_entity_id, link.target_entity_id):
                    if _get_entity(conn, project_id, key) is None:
                        raise SourceNotFoundError("linked entity not found in project")
                for statement_id in link.statement_ids:
                    if not conn.execute(
                        "SELECT 1 FROM statements WHERE project_id=? AND id=?",
                        (project_id, statement_id),
                    ).fetchone():
                        raise SourceNotFoundError("link references an unobserved statement")
                conn.execute(
                    "INSERT INTO entity_links VALUES(?,?,?,?,?) ON CONFLICT(project_id,id) DO NOTHING",
                    (
                        project_id,
                        link.id,
                        link.source_entity_id,
                        link.target_entity_id,
                        link.model_dump_json(),
                    ),
                )
            for proposal in proposals:
                _record_judgement(conn, project_id, proposal)
            return out

        return await self._call_tx(work)

    async def read_canvas(self, project_id: str) -> CanvasView:
        def load() -> CanvasView:
            conn = self._conn
            entities = _entities(conn, project_id)
            judgements = _judgements(conn, project_id)
            graph = ResolutionGraph(judgements)
            evidence = _statements(conn, project_id)
            dates: dict[str, datetime] = {}
            for item in evidence:
                dates[item.entity_id] = min(
                    dates.get(item.entity_id, item.first_seen), item.first_seen
                )
            contested = {
                statement.entity_id
                for statement in apply_contradictions(evidence, graph)
                if statement.opinion_state == "contested"
            }
            links = conn.execute(
                "SELECT payload FROM entity_links WHERE project_id=? ORDER BY id", (project_id,)
            )
            return CanvasView(
                nodes=list(read_nodes(conn, project_id)),
                entities=entities,
                judgements=judgements,
                links=[EntityLink.model_validate_json(row["payload"]) for row in links],
                contested_entity_ids=sorted(contested),
                resolution_groups={entity.id: graph.root(entity.id) for entity in entities},
                evidence_dates=dates,
            )

        return await self._call(load)

    async def patch_canvas(self, project_id: str, patch: CanvasPatch) -> None:
        def work(conn: sqlite3.Connection) -> None:
            require_project(conn, project_id, active=True)
            nodes = {node.entity_id: node for node in read_nodes(conn, project_id)}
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
                write_node(conn, nodes[value.entity_id])

        await self._call_tx(work)

    async def read_statements(self, project_id: str, entity_id: str) -> list[Statement]:
        def load() -> list[Statement]:
            conn = self._conn
            if _get_entity(conn, project_id, entity_id) is None:
                raise SourceNotFoundError("investigation entity not found in project")
            graph = ResolutionGraph(_judgements(conn, project_id))
            return [
                evidence
                for evidence in apply_contradictions(_statements(conn, project_id), graph)
                if graph.root(evidence.entity_id) == graph.root(entity_id)
            ]

        return await self._call(load)

    async def set_judgement(self, project_id: str, judgement: ResolutionJudgement) -> None:
        def work(conn: sqlite3.Connection) -> None:
            require_project(conn, project_id, active=True)
            _record_judgement(conn, project_id, judgement)

        await self._call_tx(work)

    async def delete_judgement(self, project_id: str, a: str, b: str) -> bool:
        def work(conn: sqlite3.Connection) -> bool:
            require_project(conn, project_id, active=True)
            return (
                conn.execute(
                    "DELETE FROM resolution_judgements WHERE project_id=? AND entity_a=? AND entity_b=?",
                    (project_id, *sorted((a, b))),
                ).rowcount
                != 0
            )

        return await self._call_tx(work)

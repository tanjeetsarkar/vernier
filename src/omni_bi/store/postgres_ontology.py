"""PostgreSQL persistence for typed `ontology_nodes`, `ontology_edges`, and `thread_memory`."""

from __future__ import annotations

import json
from collections.abc import Sequence

import asyncpg

from omni_bi.models import ThreadMemory
from omni_bi.ontology.resolver import canonical_key, make_edge_id, merge_node
from omni_bi.ontology.schema import CrossProjectLink, OntologyEdge, OntologyNode
from omni_bi.store.postgres_base import (
    PostgresBase,
    iso_utc,
    parse_dt_req,
    pg_require_project,
    row_count,
)


def _row_to_node(row: asyncpg.Record) -> OntologyNode:
    return OntologyNode(
        node_id=str(row["node_id"]),
        project_id=str(row["project_id"]),
        label=str(row["label"]),
        entity_type=str(row["entity_type"]),
        aliases=[str(a) for a in json.loads(str(row["aliases_json"]))],
        summary=str(row["summary"]),
        source_ids=[str(s) for s in json.loads(str(row["source_ids_json"]))],
        report_block_ids=[str(b) for b in json.loads(str(row["report_block_ids_json"]))],
        mention_count=int(row["mention_count"]),
        updated_at=parse_dt_req(row["updated_at"]),
    )


def _row_to_edge(row: asyncpg.Record) -> OntologyEdge:
    return OntologyEdge(
        edge_id=str(row["edge_id"]),
        project_id=str(row["project_id"]),
        source_node_id=str(row["source_node_id"]),
        target_node_id=str(row["target_node_id"]),
        relation=str(row["relation"]),
        evidence_quote=str(row["evidence_quote"]),
        source_id=str(row["source_id"]),
        confidence=float(row["confidence"]),
        created_at=parse_dt_req(row["created_at"]),
    )


class PostgresOntologyMixin(PostgresBase):
    async def upsert_ontology_graph(
        self,
        project_id: str,
        nodes: Sequence[OntologyNode],
        edges: Sequence[OntologyEdge],
    ) -> tuple[int, int, int]:
        async with self._tx() as conn:
            await pg_require_project(conn, project_id)
            nodes_added = 0
            edges_added = 0
            id_remap: dict[str, str] = {}

            for node in nodes:
                ckey = canonical_key(node.label)
                row = await conn.fetchrow(
                    "SELECT * FROM ontology_nodes WHERE project_id=$1 AND canonical_key=$2 LIMIT 1",
                    project_id,
                    ckey,
                )
                if row is None:
                    scoped = node.model_copy(update={"project_id": project_id})
                    await conn.execute(
                        """INSERT INTO ontology_nodes (
                            project_id, node_id, canonical_key, label, entity_type,
                            aliases_json, summary, source_ids_json, report_block_ids_json,
                            mention_count, updated_at
                        ) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)""",
                        project_id,
                        scoped.node_id,
                        ckey,
                        scoped.label,
                        scoped.entity_type,
                        json.dumps(scoped.aliases),
                        scoped.summary,
                        json.dumps(scoped.source_ids),
                        json.dumps(scoped.report_block_ids),
                        max(1, scoped.mention_count),
                        iso_utc(scoped.updated_at),
                    )
                    id_remap[node.node_id] = scoped.node_id
                    nodes_added += 1
                else:
                    existing = _row_to_node(row)
                    merged = merge_node(existing, node.model_copy(update={"project_id": project_id}))
                    await conn.execute(
                        """UPDATE ontology_nodes SET
                            entity_type=$1, aliases_json=$2, summary=$3,
                            source_ids_json=$4, report_block_ids_json=$5,
                            mention_count=$6, updated_at=$7
                           WHERE project_id=$8 AND node_id=$9""",
                        merged.entity_type,
                        json.dumps(merged.aliases),
                        merged.summary,
                        json.dumps(merged.source_ids),
                        json.dumps(merged.report_block_ids),
                        merged.mention_count,
                        iso_utc(merged.updated_at),
                        project_id,
                        existing.node_id,
                    )
                    id_remap[node.node_id] = existing.node_id

            existing_rows = await conn.fetch(
                "SELECT node_id FROM ontology_nodes WHERE project_id=$1", project_id
            )
            existing_node_ids = {str(r["node_id"]) for r in existing_rows}

            for edge in edges:
                src = id_remap.get(edge.source_node_id, edge.source_node_id)
                dst = id_remap.get(edge.target_node_id, edge.target_node_id)
                if src == dst or src not in existing_node_ids or dst not in existing_node_ids:
                    continue
                eid = make_edge_id(src, edge.relation, dst)
                tag = await conn.execute(
                    """INSERT INTO ontology_edges (
                        project_id, edge_id, source_node_id, target_node_id,
                        relation, evidence_quote, source_id, confidence, created_at
                    ) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9)
                    ON CONFLICT(project_id, edge_id) DO NOTHING""",
                    project_id,
                    eid,
                    src,
                    dst,
                    edge.relation,
                    edge.evidence_quote,
                    edge.source_id,
                    edge.confidence,
                    iso_utc(edge.created_at),
                )
                edges_added += row_count(tag)

            return nodes_added, edges_added, len(existing_node_ids)

    async def list_ontology_nodes(
        self, project_id: str, *, entity_types: Sequence[str] | None = None
    ) -> list[OntologyNode]:
        async with self._acquire() as conn:
            if entity_types:
                lowered = [t.strip().lower() for t in entity_types if t.strip()]
                if not lowered:
                    return []
                rows = await conn.fetch(
                    "SELECT * FROM ontology_nodes WHERE project_id=$1 "
                    "AND lower(entity_type) = ANY($2::text[]) "
                    "ORDER BY mention_count DESC, label ASC",
                    project_id,
                    lowered,
                )
            else:
                rows = await conn.fetch(
                    "SELECT * FROM ontology_nodes WHERE project_id=$1 "
                    "ORDER BY mention_count DESC, label ASC",
                    project_id,
                )
        return [_row_to_node(r) for r in rows]

    async def list_ontology_edges(self, project_id: str) -> list[OntologyEdge]:
        async with self._acquire() as conn:
            rows = await conn.fetch(
                "SELECT * FROM ontology_edges WHERE project_id=$1 ORDER BY edge_id ASC",
                project_id,
            )
        return [_row_to_edge(r) for r in rows]

    async def get_ontology_node(self, project_id: str, node_id: str) -> OntologyNode | None:
        async with self._acquire() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM ontology_nodes WHERE project_id=$1 AND node_id=$2",
                project_id,
                node_id,
            )
        return _row_to_node(row) if row is not None else None

    async def find_cross_project_nodes(
        self, exclude_project_id: str, canonical_keys: Sequence[str]
    ) -> list[CrossProjectLink]:
        keys = list(dict.fromkeys(k for k in canonical_keys if k))
        if not keys:
            return []
        async with self._acquire() as conn:
            rows = await conn.fetch(
                """SELECT n.canonical_key, n.node_id, n.project_id, p.name AS project_name,
                          n.label, n.entity_type
                   FROM ontology_nodes n
                   JOIN projects p ON p.id = n.project_id
                   WHERE n.project_id != $1 AND n.canonical_key = ANY($2::text[])
                   ORDER BY n.canonical_key, p.name""",
                exclude_project_id,
                keys,
            )
        return [
            CrossProjectLink(
                canonical_key=str(r["canonical_key"]),
                node_id=str(r["node_id"]),
                other_project_id=str(r["project_id"]),
                other_project_name=str(r["project_name"]),
                label=str(r["label"]),
                entity_type=str(r["entity_type"]),
            )
            for r in rows
        ]

    async def get_thread_memory(self, thread_id: str) -> ThreadMemory | None:
        async with self._acquire() as conn:
            row = await conn.fetchrow("SELECT * FROM thread_memory WHERE thread_id=$1", thread_id)
        if row is None:
            return None
        return ThreadMemory(
            thread_id=str(row["thread_id"]),
            project_id=str(row["project_id"]),
            rolling_summary=str(row["rolling_summary"]),
            summarized_up_to_turn=int(row["summarized_up_to_turn"]),
            updated_at=parse_dt_req(row["updated_at"]),
        )

    async def upsert_thread_memory(self, memory: ThreadMemory) -> ThreadMemory:
        async with self._acquire() as conn:
            await conn.execute(
                """INSERT INTO thread_memory (
                    thread_id, project_id, rolling_summary, summarized_up_to_turn, updated_at
                ) VALUES ($1,$2,$3,$4,$5)
                ON CONFLICT(thread_id) DO UPDATE SET
                    rolling_summary=EXCLUDED.rolling_summary,
                    summarized_up_to_turn=EXCLUDED.summarized_up_to_turn,
                    updated_at=EXCLUDED.updated_at""",
                memory.thread_id,
                memory.project_id,
                memory.rolling_summary,
                memory.summarized_up_to_turn,
                iso_utc(memory.updated_at),
            )
        return memory

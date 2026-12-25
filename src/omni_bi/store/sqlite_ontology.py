"""SQLite persistence for typed `ontology_nodes`, `ontology_edges`, and `thread_memory`."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence
from datetime import UTC, datetime

from omni_bi.models import ThreadMemory
from omni_bi.ontology.resolver import canonical_key, make_edge_id, merge_node
from omni_bi.ontology.schema import CrossProjectLink, OntologyEdge, OntologyNode
from omni_bi.store.sqlite_base import SQLiteBase
from omni_bi.store.sqlite_project_schema import require_project


def _iso(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat()


def _row_to_node(row: sqlite3.Row) -> OntologyNode:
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
        updated_at=datetime.fromisoformat(str(row["updated_at"])),
    )


def _row_to_edge(row: sqlite3.Row) -> OntologyEdge:
    return OntologyEdge(
        edge_id=str(row["edge_id"]),
        project_id=str(row["project_id"]),
        source_node_id=str(row["source_node_id"]),
        target_node_id=str(row["target_node_id"]),
        relation=str(row["relation"]),
        evidence_quote=str(row["evidence_quote"]),
        source_id=str(row["source_id"]),
        confidence=float(row["confidence"]),
        created_at=datetime.fromisoformat(str(row["created_at"])),
    )


class OntologyMixin(SQLiteBase):
    """CRUD, alias-merging upsert, cross-project bridging, and thread memory storage."""

    async def upsert_ontology_graph(
        self,
        project_id: str,
        nodes: Sequence[OntologyNode],
        edges: Sequence[OntologyEdge],
    ) -> tuple[int, int, int]:
        """Merge nodes by `(project_id, canonical_key)` and insert remapped directed edges.

        Returns `(nodes_added, edges_added, total_nodes)`.
        """

        def work(conn: sqlite3.Connection) -> tuple[int, int, int]:
            require_project(conn, project_id)
            nodes_added = 0
            edges_added = 0
            id_remap: dict[str, str] = {}

            for node in nodes:
                ckey = canonical_key(node.label)
                row = conn.execute(
                    "SELECT * FROM ontology_nodes WHERE project_id=? AND canonical_key=? LIMIT 1",
                    (project_id, ckey),
                ).fetchone()
                if row is None:
                    scoped = node.model_copy(update={"project_id": project_id})
                    conn.execute(
                        """INSERT INTO ontology_nodes (
                            project_id, node_id, canonical_key, label, entity_type,
                            aliases_json, summary, source_ids_json, report_block_ids_json,
                            mention_count, updated_at
                        ) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                        (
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
                            _iso(scoped.updated_at),
                        ),
                    )
                    id_remap[node.node_id] = scoped.node_id
                    nodes_added += 1
                else:
                    existing = _row_to_node(row)
                    merged = merge_node(existing, node.model_copy(update={"project_id": project_id}))
                    conn.execute(
                        """UPDATE ontology_nodes SET
                            entity_type=?, aliases_json=?, summary=?,
                            source_ids_json=?, report_block_ids_json=?,
                            mention_count=?, updated_at=?
                           WHERE project_id=? AND node_id=?""",
                        (
                            merged.entity_type,
                            json.dumps(merged.aliases),
                            merged.summary,
                            json.dumps(merged.source_ids),
                            json.dumps(merged.report_block_ids),
                            merged.mention_count,
                            _iso(merged.updated_at),
                            project_id,
                            existing.node_id,
                        ),
                    )
                    id_remap[node.node_id] = existing.node_id

            existing_node_ids = {
                str(r[0])
                for r in conn.execute(
                    "SELECT node_id FROM ontology_nodes WHERE project_id=?", (project_id,)
                ).fetchall()
            }
            for edge in edges:
                src = id_remap.get(edge.source_node_id, edge.source_node_id)
                dst = id_remap.get(edge.target_node_id, edge.target_node_id)
                if src == dst or src not in existing_node_ids or dst not in existing_node_ids:
                    continue
                eid = make_edge_id(src, edge.relation, dst)
                cur = conn.execute(
                    """INSERT INTO ontology_edges (
                        project_id, edge_id, source_node_id, target_node_id,
                        relation, evidence_quote, source_id, confidence, created_at
                    ) VALUES (?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(project_id, edge_id) DO NOTHING""",
                    (
                        project_id,
                        eid,
                        src,
                        dst,
                        edge.relation,
                        edge.evidence_quote,
                        edge.source_id,
                        edge.confidence,
                        _iso(edge.created_at),
                    ),
                )
                edges_added += cur.rowcount

            return nodes_added, edges_added, len(existing_node_ids)

        return await self._call_tx(work)

    async def list_ontology_nodes(
        self, project_id: str, *, entity_types: Sequence[str] | None = None
    ) -> list[OntologyNode]:
        if entity_types:
            lowered = [t.strip().lower() for t in entity_types if t.strip()]
            if not lowered:
                return []
            placeholders = ", ".join("?" for _ in lowered)
            rows = await self._call(
                lambda: self._conn.execute(
                    f"SELECT * FROM ontology_nodes WHERE project_id=? "
                    f"AND lower(entity_type) IN ({placeholders}) "
                    "ORDER BY mention_count DESC, label ASC",
                    (project_id, *lowered),
                ).fetchall()
            )
        else:
            rows = await self._call(
                lambda: self._conn.execute(
                    "SELECT * FROM ontology_nodes WHERE project_id=? "
                    "ORDER BY mention_count DESC, label ASC",
                    (project_id,),
                ).fetchall()
            )
        return [_row_to_node(r) for r in rows]

    async def list_ontology_edges(self, project_id: str) -> list[OntologyEdge]:
        rows = await self._call(
            lambda: self._conn.execute(
                "SELECT * FROM ontology_edges WHERE project_id=? ORDER BY edge_id ASC",
                (project_id,),
            ).fetchall()
        )
        return [_row_to_edge(r) for r in rows]

    async def get_ontology_node(self, project_id: str, node_id: str) -> OntologyNode | None:
        row = await self._call(
            lambda: self._conn.execute(
                "SELECT * FROM ontology_nodes WHERE project_id=? AND node_id=?",
                (project_id, node_id),
            ).fetchone()
        )
        return _row_to_node(row) if row is not None else None

    async def find_cross_project_nodes(
        self, exclude_project_id: str, canonical_keys: Sequence[str]
    ) -> list[CrossProjectLink]:
        keys = list(dict.fromkeys(k for k in canonical_keys if k))
        if not keys:
            return []
        placeholders = ", ".join("?" for _ in keys)
        rows = await self._call(
            lambda: self._conn.execute(
                f"""SELECT n.canonical_key, n.node_id, n.project_id, p.name AS project_name,
                           n.label, n.entity_type
                    FROM ontology_nodes n
                    JOIN projects p ON p.id = n.project_id
                    WHERE n.project_id != ? AND n.canonical_key IN ({placeholders})
                    ORDER BY n.canonical_key, p.name""",
                (exclude_project_id, *keys),
            ).fetchall()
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

    # --- thread_memory ---------------------------------------------------------------------

    async def get_thread_memory(self, thread_id: str) -> ThreadMemory | None:
        row = await self._call(
            lambda: self._conn.execute(
                "SELECT * FROM thread_memory WHERE thread_id=?", (thread_id,)
            ).fetchone()
        )
        if row is None:
            return None
        return ThreadMemory(
            thread_id=str(row["thread_id"]),
            project_id=str(row["project_id"]),
            rolling_summary=str(row["rolling_summary"]),
            summarized_up_to_turn=int(row["summarized_up_to_turn"]),
            updated_at=datetime.fromisoformat(str(row["updated_at"])),
        )

    async def upsert_thread_memory(self, memory: ThreadMemory) -> ThreadMemory:
        ts = _iso(memory.updated_at)
        await self._call(
            lambda: self._conn.execute(
                """INSERT INTO thread_memory (
                    thread_id, project_id, rolling_summary, summarized_up_to_turn, updated_at
                ) VALUES (?,?,?,?,?)
                ON CONFLICT(thread_id) DO UPDATE SET
                    rolling_summary=excluded.rolling_summary,
                    summarized_up_to_turn=excluded.summarized_up_to_turn,
                    updated_at=excluded.updated_at""",
                (
                    memory.thread_id,
                    memory.project_id,
                    memory.rolling_summary,
                    memory.summarized_up_to_turn,
                    ts,
                ),
            )
        )
        return memory

"""PostgreSQL knowledge persistence: documents (`tsvector` + `pgvector` RRF), datasets, graph."""

from __future__ import annotations

import json
from typing import Any

import asyncpg

from omni_bi.models import ColumnProfile, Dataset, Document, Edge, Entity, SearchHit, utcnow
from omni_bi.project_models import DEFAULT_PROJECT_ID
from omni_bi.store.base import Chunk
from omni_bi.store.postgres_base import (
    PostgresBase,
    dumps,
    iso_utc,
    parse_dt,
    parse_dt_req,
    pg_link_source,
    pg_require_project,
    pg_tsquery_or,
    row_count,
)

RRF_K = 60
_LINKED_IDS = "(SELECT source_id FROM project_sources WHERE project_id=$2)"


def pg_row_to_document(row: asyncpg.Record) -> Document:
    return Document(
        id=row["id"],
        source_plugin=row["source_plugin"],
        source_uri=row["source_uri"],
        title=row["title"],
        content_md=row["content_md"],
        content_hash=row["content_hash"],
        published_at=parse_dt(row["published_at"]),
        ingested_at=parse_dt_req(row["ingested_at"]),
        metadata=json.loads(row["metadata_json"]),
    )


def pg_row_to_dataset(row: asyncpg.Record) -> Dataset:
    return Dataset(
        id=row["id"],
        name=row["name"],
        source_plugin=row["source_plugin"],
        source_uri=row["source_uri"],
        blob_hash=row["blob_hash"],
        row_count=row["row_count"],
        columns=[ColumnProfile.model_validate(c) for c in json.loads(row["profile_json"])],
        ingested_at=parse_dt_req(row["ingested_at"]),
        active_snapshot_path=row["active_snapshot_path"],
        metadata=json.loads(row["metadata_json"]),
    )


class PostgresKnowledgeMixin(PostgresBase):
    async def add_document(
        self,
        doc: Document,
        chunks: list[Chunk] | None = None,
        *,
        project_id: str = DEFAULT_PROJECT_ID,
    ) -> bool:
        async with self._tx() as conn:
            _, inserted = await self._write_document(conn, doc, chunks, project_id)
            return inserted

    async def _write_document(
        self,
        conn: asyncpg.Connection,
        doc: Document,
        chunks: list[Chunk] | None,
        project_id: str,
    ) -> tuple[str, bool]:
        await pg_require_project(conn, project_id, active=True)
        status = await conn.execute(
            "INSERT INTO documents (id, source_plugin, source_uri, title, content_md, content_hash,"
            " published_at, ingested_at, metadata_json)"
            " VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9) ON CONFLICT(content_hash) DO NOTHING",
            doc.id,
            doc.source_plugin,
            doc.source_uri,
            doc.title,
            doc.content_md,
            doc.content_hash,
            iso_utc(doc.published_at),
            iso_utc(doc.ingested_at),
            dumps(doc.metadata),
        )
        if row_count(status) == 0:
            stored_id = await conn.fetchval(
                "SELECT id FROM documents WHERE content_hash=$1", doc.content_hash
            )
            assert stored_id is not None
            await pg_link_source(conn, project_id, str(stored_id), "document")
            return str(stored_id), False
        await pg_link_source(conn, project_id, doc.id, "document")
        for chunk in chunks or []:
            if len(chunk.embedding) != self.embedding_dim:
                continue
            await conn.execute(
                "INSERT INTO document_chunks (chunk_id, doc_id, chunk_text, embedding) "
                "VALUES ($1,$2,$3,$4) ON CONFLICT(chunk_id) DO NOTHING",
                chunk.chunk_id,
                doc.id,
                chunk.text,
                chunk.embedding,
            )
        return doc.id, True

    async def get_document(
        self, doc_id: str, *, project_id: str = DEFAULT_PROJECT_ID
    ) -> Document | None:
        async with self._acquire() as conn:
            row = await conn.fetchrow(
                f"SELECT * FROM documents WHERE id=$1 AND id IN {_LINKED_IDS}",
                doc_id,
                project_id,
            )
        return pg_row_to_document(row) if row else None

    async def get_document_by_hash(
        self, content_hash: str, *, project_id: str = DEFAULT_PROJECT_ID
    ) -> Document | None:
        async with self._acquire() as conn:
            row = await conn.fetchrow(
                f"SELECT * FROM documents WHERE content_hash=$1 AND id IN {_LINKED_IDS}",
                content_hash,
                project_id,
            )
        return pg_row_to_document(row) if row else None

    async def list_documents(
        self, limit: int = 50, offset: int = 0, *, project_id: str = DEFAULT_PROJECT_ID
    ) -> list[Document]:
        async with self._acquire() as conn:
            rows = await conn.fetch(
                "SELECT * FROM documents "
                "WHERE id IN (SELECT source_id FROM project_sources WHERE project_id=$1) "
                "ORDER BY COALESCE(published_at, ingested_at) DESC "
                "LIMIT $2 OFFSET $3",
                project_id,
                limit,
                offset,
            )
        return [pg_row_to_document(r) for r in rows]

    async def count_documents(self, *, project_id: str = DEFAULT_PROJECT_ID) -> int:
        async with self._acquire() as conn:
            val = await conn.fetchval(
                "SELECT COUNT(*) FROM documents "
                "WHERE id IN (SELECT source_id FROM project_sources WHERE project_id=$1)",
                project_id,
            )
        return int(val or 0)

    async def search_documents(
        self,
        query: str,
        embedding: list[float] | None = None,
        limit: int = 8,
        *,
        project_id: str = DEFAULT_PROJECT_ID,
    ) -> list[SearchHit]:
        """Hybrid retrieval: `tsvector` rank and `pgvector` cosine distance fused with RRF."""
        scores: dict[str, float] = {}
        via: dict[str, set[str]] = {}
        snippets: dict[str, str] = {}
        distances: dict[str, float] = {}
        ts_expr = pg_tsquery_or(query)
        async with self._acquire() as conn:
            if ts_expr:
                rows = await conn.fetch(
                    "WITH q AS (SELECT to_tsquery('english', $1) AS tsq) "
                    "SELECT d.id AS doc_id, "
                    "ts_headline('english', d.content_md, q.tsq, "
                    "'StartSel=**, StopSel=**, MaxWords=24, MinWords=8') AS snip, "
                    "ts_rank_cd(to_tsvector('english', coalesce(d.title,'') || ' ' || "
                    "coalesce(d.content_md,'')), q.tsq) AS rk "
                    "FROM documents d, q "
                    "WHERE to_tsvector('english', coalesce(d.title,'') || ' ' || "
                    "coalesce(d.content_md,'')) @@ q.tsq "
                    "AND d.id IN (SELECT source_id FROM project_sources WHERE project_id=$2) "
                    "ORDER BY rk DESC LIMIT $3",
                    ts_expr,
                    project_id,
                    limit * 3,
                )
                for rank, row in enumerate(rows):
                    did = str(row["doc_id"])
                    scores[did] = scores.get(did, 0.0) + 1.0 / (RRF_K + rank + 1)
                    via.setdefault(did, set()).add("lexical")
                    snippets.setdefault(did, str(row["snip"]))
            if embedding is not None and len(embedding) == self.embedding_dim:
                rows = await conn.fetch(
                    "SELECT doc_id, chunk_text, (embedding <=> $1) AS distance "
                    "FROM document_chunks "
                    "WHERE doc_id IN (SELECT source_id FROM project_sources WHERE project_id=$2) "
                    "ORDER BY distance ASC LIMIT $3",
                    embedding,
                    project_id,
                    limit * 4,
                )
                seen: list[str] = []
                for row in rows:
                    did = str(row["doc_id"])
                    dist = float(row["distance"])
                    if did in seen or dist > 0.8:
                        continue
                    seen.append(did)
                    distances[did] = round(dist, 4)
                    rank = len(seen) - 1
                    scores[did] = scores.get(did, 0.0) + 1.0 / (RRF_K + rank + 1)
                    via.setdefault(did, set()).add("semantic")
                    snippets.setdefault(did, str(row["chunk_text"])[:280])

            ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)[:limit]
            hits: list[SearchHit] = []
            for doc_id, score in ranked:
                row = await conn.fetchrow(
                    "SELECT title, source_uri, published_at FROM documents WHERE id=$1", doc_id
                )
                if row is None:
                    continue
                kinds = via[doc_id]
                hits.append(
                    SearchHit(
                        doc_id=doc_id,
                        title=row["title"],
                        snippet=snippets.get(doc_id, ""),
                        source_uri=row["source_uri"],
                        published_at=parse_dt(row["published_at"]),
                        score=round(score, 6),
                        match="both" if len(kinds) == 2 else next(iter(kinds)),  # type: ignore[arg-type]
                        distance=distances.get(doc_id),
                    )
                )
            return hits

    # --- datasets --------------------------------------------------------------------------

    async def add_dataset(self, ds: Dataset, *, project_id: str = DEFAULT_PROJECT_ID) -> None:
        async with self._tx() as conn:
            await conn.execute(
                "INSERT INTO datasets (id, name, source_plugin, source_uri, blob_hash, row_count,"
                " profile_json, ingested_at, metadata_json, active_snapshot_path)"
                " VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10)",
                ds.id,
                ds.name,
                ds.source_plugin,
                ds.source_uri,
                ds.blob_hash,
                ds.row_count,
                json.dumps([c.model_dump(mode="json") for c in ds.columns]),
                iso_utc(ds.ingested_at),
                dumps(ds.metadata),
                ds.active_snapshot_path,
            )
            await pg_link_source(conn, project_id, ds.id, "dataset")

    async def update_dataset_snapshot(
        self,
        ds_id: str,
        *,
        active_snapshot_path: str,
        blob_hash: str,
        row_count: int,
        columns: list[ColumnProfile],
        metadata: dict[str, Any] | None = None,
    ) -> Dataset | None:
        async with self._tx() as conn:
            current = await conn.fetchrow(
                "SELECT metadata_json FROM datasets WHERE id=$1 FOR UPDATE", ds_id
            )
            if current is None:
                return None
            merged_meta = json.loads(current["metadata_json"])
            if metadata:
                merged_meta.update(metadata)
            row = await conn.fetchrow(
                "UPDATE datasets SET active_snapshot_path=$1, blob_hash=$2, row_count=$3,"
                " profile_json=$4, ingested_at=$5, metadata_json=$6 WHERE id=$7 RETURNING *",
                active_snapshot_path,
                blob_hash,
                row_count,
                json.dumps([c.model_dump(mode="json") for c in columns]),
                utcnow().isoformat(),
                dumps(merged_meta),
                ds_id,
            )
        return pg_row_to_dataset(row) if row else None

    async def get_dataset(
        self, ds_id: str, *, project_id: str = DEFAULT_PROJECT_ID
    ) -> Dataset | None:
        async with self._acquire() as conn:
            row = await conn.fetchrow(
                f"SELECT * FROM datasets WHERE id=$1 AND id IN {_LINKED_IDS}",
                ds_id,
                project_id,
            )
        return pg_row_to_dataset(row) if row else None

    async def get_dataset_by_blob(self, blob_hash: str) -> Dataset | None:
        async with self._acquire() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM datasets WHERE blob_hash=$1 ORDER BY ingested_at DESC LIMIT 1",
                blob_hash,
            )
        return pg_row_to_dataset(row) if row else None

    async def get_dataset_by_name(self, name: str) -> Dataset | None:
        async with self._acquire() as conn:
            row = await conn.fetchrow("SELECT * FROM datasets WHERE name=$1", name)
        return pg_row_to_dataset(row) if row else None

    async def list_datasets(self, *, project_id: str = DEFAULT_PROJECT_ID) -> list[Dataset]:
        async with self._acquire() as conn:
            rows = await conn.fetch(
                "SELECT * FROM datasets "
                "WHERE id IN (SELECT source_id FROM project_sources WHERE project_id=$1) "
                "ORDER BY ingested_at DESC",
                project_id,
            )
        return [pg_row_to_dataset(r) for r in rows]

    # --- entity graph ----------------------------------------------------------------------

    async def add_entity(self, entity: Entity) -> None:
        async with self._acquire() as conn:
            await conn.execute(
                "INSERT INTO entities (id, name, entity_type, aliases_json, source_doc_ids_json) "
                "VALUES ($1,$2,$3,$4,$5) ON CONFLICT (id) DO UPDATE SET "
                "name=EXCLUDED.name, entity_type=EXCLUDED.entity_type, "
                "aliases_json=EXCLUDED.aliases_json, "
                "source_doc_ids_json=EXCLUDED.source_doc_ids_json",
                entity.id,
                entity.name,
                entity.entity_type,
                json.dumps(entity.aliases),
                json.dumps(entity.source_doc_ids),
            )

    async def add_edge(self, edge: Edge) -> None:
        async with self._acquire() as conn:
            await conn.execute(
                "INSERT INTO edges (id, source_entity_id, target_entity_id, relation, "
                "evidence_doc_id, confidence) VALUES ($1,$2,$3,$4,$5,$6) "
                "ON CONFLICT (id) DO UPDATE SET "
                "source_entity_id=EXCLUDED.source_entity_id, "
                "target_entity_id=EXCLUDED.target_entity_id, "
                "relation=EXCLUDED.relation, evidence_doc_id=EXCLUDED.evidence_doc_id, "
                "confidence=EXCLUDED.confidence",
                edge.id,
                edge.source_entity_id,
                edge.target_entity_id,
                edge.relation,
                edge.evidence_doc_id,
                edge.confidence,
            )

    async def list_entities(self, limit: int = 200) -> list[Entity]:
        async with self._acquire() as conn:
            rows = await conn.fetch("SELECT * FROM entities LIMIT $1", limit)
        return [
            Entity(
                id=r["id"],
                name=r["name"],
                entity_type=r["entity_type"],
                aliases=json.loads(r["aliases_json"]),
                source_doc_ids=json.loads(r["source_doc_ids_json"]),
            )
            for r in rows
        ]

    async def neighborhood(self, entity_id: str, depth: int = 2) -> list[Edge]:
        sql = """
        WITH RECURSIVE reach(eid, d) AS (
            SELECT $1::text, 0
            UNION
            SELECT CASE WHEN e.source_entity_id = reach.eid THEN e.target_entity_id
                        ELSE e.source_entity_id END, reach.d + 1
            FROM edges e JOIN reach
              ON reach.eid IN (e.source_entity_id, e.target_entity_id)
            WHERE reach.d < $2
        )
        SELECT DISTINCT e.* FROM edges e
        WHERE e.source_entity_id IN (SELECT eid FROM reach)
           OR e.target_entity_id IN (SELECT eid FROM reach)
        """
        async with self._acquire() as conn:
            rows = await conn.fetch(sql, entity_id, max(depth - 1, 0))
        return [
            Edge(
                id=r["id"],
                source_entity_id=r["source_entity_id"],
                target_entity_id=r["target_entity_id"],
                relation=r["relation"],
                evidence_doc_id=r["evidence_doc_id"],
                confidence=float(r["confidence"]),
            )
            for r in rows
        ]

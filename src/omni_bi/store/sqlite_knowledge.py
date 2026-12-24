"""Knowledge persistence: documents with hybrid FTS5 + sqlite-vec search, datasets, entity graph."""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime
from typing import Any

import sqlite_vec

from omni_bi.models import ColumnProfile, Dataset, Document, Edge, Entity, SearchHit, utcnow
from omni_bi.project_models import DEFAULT_PROJECT_ID
from omni_bi.store.base import Chunk
from omni_bi.store.sqlite_base import SQLiteBase
from omni_bi.store.sqlite_project_schema import link_source, require_project

RRF_K = 60
_LINKED_IDS = "(SELECT source_id FROM project_sources WHERE project_id=?)"
_STOPWORDS = frozenset(
    [
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "did",
        "do",
        "does",
        "for",
        "from",
        "how",
        "in",
        "is",
        "it",
        "of",
        "on",
        "or",
        "the",
        "to",
        "was",
        "were",
        "what",
        "when",
        "where",
        "which",
        "who",
        "why",
        "will",
        "with",
        "should",
        "whether",
        "we",
        "our",
    ]
)


def fts_query(text: str) -> str | None:
    """Turn free text into a safe FTS5 OR-query of quoted terms (no operator injection)."""
    terms = [t for t in re.findall(r"\w+", text.lower()) if len(t) > 1 and t not in _STOPWORDS]
    return " OR ".join(f'"{t}"' for t in dict.fromkeys(terms)) or None


def _dt(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def row_to_document(row: sqlite3.Row) -> Document:
    return Document(
        id=row["id"],
        source_plugin=row["source_plugin"],
        source_uri=row["source_uri"],
        title=row["title"],
        content_md=row["content_md"],
        content_hash=row["content_hash"],
        published_at=_dt(row["published_at"]),
        ingested_at=datetime.fromisoformat(row["ingested_at"]),
        metadata=json.loads(row["metadata_json"]),
    )


def row_to_dataset(row: sqlite3.Row) -> Dataset:
    return Dataset(
        id=row["id"],
        name=row["name"],
        source_plugin=row["source_plugin"],
        source_uri=row["source_uri"],
        blob_hash=row["blob_hash"],
        row_count=row["row_count"],
        columns=[ColumnProfile.model_validate(c) for c in json.loads(row["profile_json"])],
        ingested_at=datetime.fromisoformat(row["ingested_at"]),
        active_snapshot_path=row["active_snapshot_path"],
        metadata=json.loads(row["metadata_json"]),
    )


class KnowledgeMixin(SQLiteBase):
    # --- documents -------------------------------------------------------------------------

    async def add_document(
        self,
        doc: Document,
        chunks: list[Chunk] | None = None,
        *,
        project_id: str = DEFAULT_PROJECT_ID,
    ) -> bool:
        """Link the canonical document and return whether it was newly inserted."""

        def work(conn: sqlite3.Connection) -> bool:
            return self._write_document(conn, doc, chunks, project_id)[1]

        return await self._call_tx(work)

    def _write_document(
        self, conn: sqlite3.Connection, doc: Document, chunks: list[Chunk] | None, project_id: str
    ) -> tuple[str, bool]:
        require_project(conn, project_id, active=True)
        cur = conn.execute(
            "INSERT INTO documents VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(content_hash) DO NOTHING",
            (
                doc.id,
                doc.source_plugin,
                doc.source_uri,
                doc.title,
                doc.content_md,
                doc.content_hash,
                doc.published_at.isoformat() if doc.published_at else None,
                doc.ingested_at.isoformat(),
                json.dumps(doc.metadata, default=str),
            ),
        )
        if cur.rowcount == 0:
            existing = conn.execute(
                "SELECT id FROM documents WHERE content_hash=?", (doc.content_hash,)
            ).fetchone()
            stored_id: str = existing["id"]
            link_source(conn, project_id, stored_id, "document")
            return stored_id, False
        link_source(conn, project_id, doc.id, "document")
        conn.execute(
            "INSERT INTO documents_fts(doc_id, title, content_md) VALUES (?,?,?)",
            (doc.id, doc.title, doc.content_md),
        )
        for chunk in chunks or []:
            if len(chunk.embedding) != self.embedding_dim:
                continue
            conn.execute(
                "INSERT INTO document_chunks_vec(chunk_id, doc_id, chunk_text, embedding) "
                "VALUES (?,?,?,?)",
                (
                    chunk.chunk_id,
                    doc.id,
                    chunk.text,
                    sqlite_vec.serialize_float32(chunk.embedding),
                ),
            )
        return doc.id, True

    async def get_document(
        self, doc_id: str, *, project_id: str = DEFAULT_PROJECT_ID
    ) -> Document | None:
        row = await self._call(
            lambda: self._conn.execute(
                f"SELECT * FROM documents WHERE id=? AND id IN {_LINKED_IDS}", (doc_id, project_id)
            ).fetchone()
        )
        return row_to_document(row) if row else None

    async def get_document_by_hash(
        self, content_hash: str, *, project_id: str = DEFAULT_PROJECT_ID
    ) -> Document | None:
        row = await self._call(
            lambda: self._conn.execute(
                f"SELECT * FROM documents WHERE content_hash=? AND id IN {_LINKED_IDS}",
                (content_hash, project_id),
            ).fetchone()
        )
        return row_to_document(row) if row else None

    async def list_documents(
        self, limit: int = 50, offset: int = 0, *, project_id: str = DEFAULT_PROJECT_ID
    ) -> list[Document]:
        rows = await self._call(
            lambda: self._conn.execute(
                f"SELECT * FROM documents WHERE id IN {_LINKED_IDS} "
                "ORDER BY COALESCE(published_at, ingested_at) DESC "
                "LIMIT ? OFFSET ?",
                (project_id, limit, offset),
            ).fetchall()
        )
        return [row_to_document(r) for r in rows]

    async def count_documents(self, *, project_id: str = DEFAULT_PROJECT_ID) -> int:
        row = await self._call(
            lambda: self._conn.execute(
                f"SELECT COUNT(*) FROM documents WHERE id IN {_LINKED_IDS}", (project_id,)
            ).fetchone()
        )
        return int(row[0]) if row else 0

    async def search_documents(
        self,
        query: str,
        embedding: list[float] | None = None,
        limit: int = 8,
        *,
        project_id: str = DEFAULT_PROJECT_ID,
    ) -> list[SearchHit]:
        """Hybrid retrieval: BM25 (FTS5) and cosine KNN (sqlite-vec) fused with RRF."""
        return await self._call(self._search, query, embedding, limit, project_id)

    def _search(
        self, query: str, embedding: list[float] | None, limit: int, project_id: str
    ) -> list[SearchHit]:
        scores: dict[str, float] = {}
        via: dict[str, set[str]] = {}
        snippets: dict[str, str] = {}
        distances: dict[str, float] = {}
        match = fts_query(query)
        if match:
            rows = self._conn.execute(
                "SELECT doc_id, snippet(documents_fts, 2, '**', '**', ' … ', 24) AS snip "
                f"FROM documents_fts WHERE documents_fts MATCH ? AND doc_id IN {_LINKED_IDS} "
                "ORDER BY bm25(documents_fts) LIMIT ?",
                (match, project_id, limit * 3),
            ).fetchall()
            for rank, row in enumerate(rows):
                scores[row["doc_id"]] = scores.get(row["doc_id"], 0.0) + 1.0 / (RRF_K + rank + 1)
                via.setdefault(row["doc_id"], set()).add("lexical")
                snippets.setdefault(row["doc_id"], row["snip"])
        if embedding is not None and len(embedding) == self.embedding_dim:
            rows = self._conn.execute(
                "SELECT doc_id, chunk_text, distance FROM document_chunks_vec "
                f"WHERE embedding MATCH ? AND k = ? AND doc_id IN {_LINKED_IDS} ORDER BY distance",
                (sqlite_vec.serialize_float32(embedding), limit * 4, project_id),
            ).fetchall()
            seen: list[str] = []
            for row in rows:
                if row["doc_id"] in seen or row["distance"] > 0.8:
                    continue
                seen.append(row["doc_id"])
                distances[row["doc_id"]] = round(float(row["distance"]), 4)
                rank = len(seen) - 1
                scores[row["doc_id"]] = scores.get(row["doc_id"], 0.0) + 1.0 / (RRF_K + rank + 1)
                via.setdefault(row["doc_id"], set()).add("semantic")
                snippets.setdefault(row["doc_id"], row["chunk_text"][:280])
        ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)[:limit]
        hits: list[SearchHit] = []
        for doc_id, score in ranked:
            row = self._conn.execute(
                "SELECT title, source_uri, published_at FROM documents WHERE id=?", (doc_id,)
            ).fetchone()
            if row is None:
                continue
            kinds = via[doc_id]
            hits.append(
                SearchHit(
                    doc_id=doc_id,
                    title=row["title"],
                    snippet=snippets.get(doc_id, ""),
                    source_uri=row["source_uri"],
                    published_at=_dt(row["published_at"]),
                    score=round(score, 6),
                    match="both" if len(kinds) == 2 else next(iter(kinds)),  # type: ignore[arg-type]
                    distance=distances.get(doc_id),
                )
            )
        return hits

    # --- datasets --------------------------------------------------------------------------

    async def add_dataset(self, ds: Dataset, *, project_id: str = DEFAULT_PROJECT_ID) -> None:
        def work(conn: sqlite3.Connection) -> None:
            conn.execute(
                "INSERT INTO datasets (id, name, source_plugin, source_uri, blob_hash, row_count,"
                " profile_json, ingested_at, metadata_json, active_snapshot_path)"
                " VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    ds.id,
                    ds.name,
                    ds.source_plugin,
                    ds.source_uri,
                    ds.blob_hash,
                    ds.row_count,
                    json.dumps([c.model_dump(mode="json") for c in ds.columns]),
                    ds.ingested_at.isoformat(),
                    json.dumps(ds.metadata, default=str),
                    ds.active_snapshot_path,
                ),
            )
            link_source(conn, project_id, ds.id, "dataset")

        await self._call_tx(work)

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
        def work(conn: sqlite3.Connection) -> sqlite3.Row | None:
            current = conn.execute(
                "SELECT metadata_json FROM datasets WHERE id=?", (ds_id,)
            ).fetchone()
            if current is None:
                return None
            merged_meta = json.loads(current["metadata_json"])
            if metadata:
                merged_meta.update(metadata)
            conn.execute(
                "UPDATE datasets SET active_snapshot_path=?, blob_hash=?, row_count=?,"
                " profile_json=?, ingested_at=?, metadata_json=? WHERE id=?",
                (
                    active_snapshot_path,
                    blob_hash,
                    row_count,
                    json.dumps([c.model_dump(mode="json") for c in columns]),
                    utcnow().isoformat(),
                    json.dumps(merged_meta, default=str),
                    ds_id,
                ),
            )
            return conn.execute("SELECT * FROM datasets WHERE id=?", (ds_id,)).fetchone()

        row = await self._call_tx(work)
        return row_to_dataset(row) if row else None

    async def get_dataset(
        self, ds_id: str, *, project_id: str = DEFAULT_PROJECT_ID
    ) -> Dataset | None:
        row = await self._call(
            lambda: self._conn.execute(
                f"SELECT * FROM datasets WHERE id=? AND id IN {_LINKED_IDS}", (ds_id, project_id)
            ).fetchone()
        )
        return row_to_dataset(row) if row else None

    async def get_dataset_by_blob(self, blob_hash: str) -> Dataset | None:
        row = await self._call(
            lambda: self._conn.execute(
                "SELECT * FROM datasets WHERE blob_hash=? ORDER BY ingested_at DESC LIMIT 1",
                (blob_hash,),
            ).fetchone()
        )
        return row_to_dataset(row) if row else None

    async def get_dataset_by_name(self, name: str) -> Dataset | None:
        row = await self._call(
            lambda: self._conn.execute("SELECT * FROM datasets WHERE name=?", (name,)).fetchone()
        )
        return row_to_dataset(row) if row else None

    async def list_datasets(self, *, project_id: str = DEFAULT_PROJECT_ID) -> list[Dataset]:
        rows = await self._call(
            lambda: self._conn.execute(
                f"SELECT * FROM datasets WHERE id IN {_LINKED_IDS} ORDER BY ingested_at DESC",
                (project_id,),
            ).fetchall()
        )
        return [row_to_dataset(r) for r in rows]

    # --- entity graph ----------------------------------------------------------------------

    async def add_entity(self, entity: Entity) -> None:
        await self._call(
            lambda: self._conn.execute(
                "INSERT OR REPLACE INTO entities VALUES (?,?,?,?,?)",
                (
                    entity.id,
                    entity.name,
                    entity.entity_type,
                    json.dumps(entity.aliases),
                    json.dumps(entity.source_doc_ids),
                ),
            )
        )

    async def add_edge(self, edge: Edge) -> None:
        await self._call(
            lambda: self._conn.execute(
                "INSERT OR REPLACE INTO edges VALUES (?,?,?,?,?,?)",
                (
                    edge.id,
                    edge.source_entity_id,
                    edge.target_entity_id,
                    edge.relation,
                    edge.evidence_doc_id,
                    edge.confidence,
                ),
            )
        )

    async def list_entities(self, limit: int = 200) -> list[Entity]:
        rows = await self._call(
            lambda: self._conn.execute("SELECT * FROM entities LIMIT ?", (limit,)).fetchall()
        )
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
        """Edges reachable from an entity within `depth` hops (recursive CTE)."""
        sql = """
        WITH RECURSIVE reach(eid, d) AS (
            SELECT ?, 0
            UNION
            SELECT CASE WHEN e.source_entity_id = reach.eid THEN e.target_entity_id
                        ELSE e.source_entity_id END, reach.d + 1
            FROM edges e JOIN reach
              ON reach.eid IN (e.source_entity_id, e.target_entity_id)
            WHERE reach.d < ?
        )
        SELECT DISTINCT e.* FROM edges e
        WHERE e.source_entity_id IN (SELECT eid FROM reach)
           OR e.target_entity_id IN (SELECT eid FROM reach)
        """
        rows: list[Any] = await self._call(
            lambda: self._conn.execute(sql, (entity_id, max(depth - 1, 0))).fetchall()
        )
        return [
            Edge(
                id=r["id"],
                source_entity_id=r["source_entity_id"],
                target_entity_id=r["target_entity_id"],
                relation=r["relation"],
                evidence_doc_id=r["evidence_doc_id"],
                confidence=r["confidence"],
            )
            for r in rows
        ]

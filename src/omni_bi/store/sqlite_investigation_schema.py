"""Version-five investigative records and transactional canvas links."""

import sqlite3
from collections.abc import Iterable

from omni_bi.acquisition_models import BlockedSource
from omni_bi.investigation_models import CanonicalEntity, CanvasNode, EntityCandidate
from omni_bi.models import utcnow

_DDL = (
    """CREATE TABLE canonical_entities (
        id TEXT PRIMARY KEY, schema_type TEXT NOT NULL, payload TEXT NOT NULL
    )""",
    """CREATE TABLE statements (
        project_id TEXT NOT NULL REFERENCES projects(id), id TEXT NOT NULL,
        entity_id TEXT NOT NULL REFERENCES canonical_entities(id),
        prop TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(project_id,id)
    )""",
    "CREATE INDEX statements_by_entity ON statements(project_id,entity_id,prop)",
    """CREATE TABLE entity_links (
        project_id TEXT NOT NULL REFERENCES projects(id), id TEXT NOT NULL,
        source_entity_id TEXT NOT NULL REFERENCES canonical_entities(id),
        target_entity_id TEXT NOT NULL REFERENCES canonical_entities(id),
        payload TEXT NOT NULL, PRIMARY KEY(project_id,id)
    )""",
    """CREATE TABLE resolution_judgements (
        project_id TEXT NOT NULL REFERENCES projects(id), entity_a TEXT NOT NULL,
        entity_b TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(project_id,entity_a,entity_b)
    )""",
    """CREATE TABLE canvas_nodes (
        project_id TEXT NOT NULL REFERENCES projects(id),
        entity_id TEXT NOT NULL REFERENCES canonical_entities(id),
        payload TEXT NOT NULL, PRIMARY KEY(project_id,entity_id)
    )""",
    """CREATE TABLE transform_jobs (
        id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id),
        entity_id TEXT NOT NULL REFERENCES canonical_entities(id), status TEXT NOT NULL,
        payload TEXT NOT NULL
    )""",
    """CREATE TABLE transform_job_events (
        job_id TEXT NOT NULL REFERENCES transform_jobs(id), seq INTEGER NOT NULL, payload TEXT NOT NULL,
        PRIMARY KEY(job_id,seq)
    )""",
    """CREATE TABLE transform_cache (
        cache_key TEXT PRIMARY KEY, payload_json TEXT NOT NULL, expires_at TEXT NOT NULL
    )""",
)


def write_candidate(
    conn: sqlite3.Connection, project_id: str, candidate: EntityCandidate
) -> CanonicalEntity:
    now = utcnow()
    existing = conn.execute(
        "SELECT payload FROM canonical_entities WHERE id=?", (candidate.id,)
    ).fetchone()
    entity = (
        CanonicalEntity.model_validate_json(existing["payload"])
        if existing
        else CanonicalEntity(**candidate.model_dump(), created_at=now, updated_at=now)
    )
    if not existing:
        conn.execute(
            "INSERT INTO canonical_entities VALUES (?,?,?)",
            (entity.id, entity.schema_type, entity.model_dump_json()),
        )
    conn.execute(
        "INSERT INTO project_entities VALUES(?,?,?) ON CONFLICT DO NOTHING",
        (project_id, entity.id, now.isoformat()),
    )
    node = CanvasNode(project_id=project_id, entity_id=entity.id, node_kind=entity.schema_type)
    conn.execute(
        "INSERT INTO canvas_nodes VALUES(?,?,?) ON CONFLICT DO NOTHING",
        (project_id, entity.id, node.model_dump_json()),
    )
    return entity


def read_nodes(conn: sqlite3.Connection, project_id: str) -> Iterable[CanvasNode]:
    rows = conn.execute(
        "SELECT payload FROM canvas_nodes WHERE project_id=? ORDER BY entity_id", (project_id,)
    )
    return (CanvasNode.model_validate_json(row["payload"]) for row in rows)


def write_node(conn: sqlite3.Connection, node: CanvasNode) -> None:
    conn.execute(
        "UPDATE canvas_nodes SET payload=? WHERE project_id=? AND entity_id=?",
        (node.model_dump_json(), node.project_id, node.entity_id),
    )


def link_blocked_node(conn: sqlite3.Connection, source: BlockedSource) -> None:
    entity = write_candidate(
        conn,
        source.project_id,
        EntityCandidate(
            id=source.id,
            schema_type="Document",
            primary_name=(source.metadata.title or source.url)[:300],
        ),
    )
    row = conn.execute(
        "SELECT payload FROM canvas_nodes WHERE project_id=? AND entity_id=?",
        (source.project_id, entity.id),
    ).fetchone()
    node = CanvasNode.model_validate_json(row["payload"])
    node.ui_state = source.ui_state
    node.ui_meta = {
        "url": source.original_url,
        "reason": source.reason,
        "blocked_source_id": source.id,
        "clip_sha256": source.clip_sha256,
        "resolved_document_id": source.resolved_document_id,
        "primary_source_pivots": source.primary_source_pivots,
    }
    write_node(conn, node)
    if source.resolved_document_id is not None:
        entity.source_document_id = source.resolved_document_id
        entity.updated_at = utcnow()
        conn.execute(
            "UPDATE canonical_entities SET payload=? WHERE id=?",
            (entity.model_dump_json(), entity.id),
        )


def migrate_investigation(conn: sqlite3.Connection) -> None:
    for ddl in _DDL:
        conn.execute(ddl)
    for row in conn.execute("SELECT payload FROM blocked_sources").fetchall():
        link_blocked_node(conn, BlockedSource.model_validate_json(row["payload"]))

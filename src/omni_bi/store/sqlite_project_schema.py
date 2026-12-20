"""Project schema and version-three migration for existing workspaces."""

import sqlite3

from omni_bi.models import utcnow
from omni_bi.project_models import DEFAULT_PROJECT_ID, ProjectSourceKind
from omni_bi.store.base import ProjectConflictError, ProjectNotFoundError

PROJECT_DDL = (
    """CREATE TABLE projects (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        name_source TEXT NOT NULL DEFAULT 'default',
        name_locked INTEGER NOT NULL DEFAULT 0,
        goal_summary TEXT NOT NULL DEFAULT '',
        domain_tags_json TEXT NOT NULL DEFAULT '[]',
        include_global_knowledge INTEGER NOT NULL DEFAULT 0,
        status TEXT NOT NULL DEFAULT 'active',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        refinement_done INTEGER NOT NULL DEFAULT 0
    )""",
    """CREATE TABLE project_sources (
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        source_id TEXT NOT NULL,
        source_kind TEXT NOT NULL CHECK(source_kind IN ('document', 'dataset')),
        linked_at TEXT NOT NULL,
        PRIMARY KEY (project_id, source_id)
    )""",
    """CREATE TABLE project_entities (
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        entity_id TEXT NOT NULL,
        linked_at TEXT NOT NULL,
        PRIMARY KEY (project_id, entity_id)
    )""",
    """CREATE TABLE adaptations (
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        scope TEXT NOT NULL DEFAULT 'project',
        kind TEXT NOT NULL,
        summary TEXT NOT NULL,
        target_id TEXT NOT NULL,
        before_json TEXT NOT NULL DEFAULT '{}',
        after_json TEXT NOT NULL DEFAULT '{}',
        evidence_run_ids_json TEXT NOT NULL DEFAULT '[]',
        status TEXT NOT NULL DEFAULT 'active',
        created_at TEXT NOT NULL
    )""",
)

PROJECT_SEMANTIC_DDL = f"""CREATE TABLE semantic_entries (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    name TEXT NOT NULL,
    description TEXT NOT NULL,
    dataset_name TEXT,
    sql_expression TEXT,
    synonyms_json TEXT NOT NULL DEFAULT '[]',
    endorsed INTEGER NOT NULL DEFAULT 1,
    source_run_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    project_id TEXT NOT NULL DEFAULT '{DEFAULT_PROJECT_ID}',
    UNIQUE(project_id, name)
)"""


def migrate_projects(conn: sqlite3.Connection) -> None:
    for ddl in PROJECT_DDL:
        conn.execute(ddl)
    now = utcnow().isoformat()
    conn.execute(
        "INSERT INTO projects (id, name, created_at, updated_at) VALUES (?, ?, ?, ?)",
        (DEFAULT_PROJECT_ID, "Default Workspace", now, now),
    )
    for table, kind in (("documents", "document"), ("datasets", "dataset")):
        conn.execute(
            f"INSERT INTO project_sources SELECT ?, id, ?, ingested_at FROM {table}",
            (DEFAULT_PROJECT_ID, kind),
        )
    for table in ("threads", "runs", "decisions"):
        conn.execute(
            f"ALTER TABLE {table} ADD COLUMN project_id TEXT NOT NULL DEFAULT '{DEFAULT_PROJECT_ID}'"
        )
        conn.execute(f"CREATE INDEX idx_{table}_project ON {table}(project_id)")
    conn.execute("ALTER TABLE source_digests ADD COLUMN context_free INTEGER NOT NULL DEFAULT 0")
    conn.execute("ALTER TABLE semantic_entries RENAME TO semantic_entries_v2")
    conn.execute(PROJECT_SEMANTIC_DDL)
    conn.execute(
        "INSERT INTO semantic_entries (id, kind, name, description, dataset_name, sql_expression,"
        " synonyms_json, endorsed, source_run_id, created_at, updated_at)"
        " SELECT id, kind, name, description, dataset_name, sql_expression, synonyms_json,"
        " endorsed, source_run_id, created_at, updated_at FROM semantic_entries_v2"
    )
    conn.execute("DROP TABLE semantic_entries_v2")


def require_project(
    conn: sqlite3.Connection, project_id: str, *, active: bool = False
) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
    if row is None:
        raise ProjectNotFoundError("project not found")
    if active and row["status"] != "active":
        raise ProjectConflictError("project is archived")
    return row


def link_source(
    conn: sqlite3.Connection, project_id: str, source_id: str, kind: ProjectSourceKind
) -> None:
    now = utcnow().isoformat()
    cur = conn.execute(
        "INSERT INTO project_sources VALUES (?, ?, ?, ?) ON CONFLICT DO NOTHING",
        (project_id, source_id, kind, now),
    )
    if cur.rowcount:
        conn.execute("UPDATE projects SET updated_at=? WHERE id=?", (now, project_id))

"""Schema-six migration for auditable learning and decision outcomes."""

import sqlite3

DDL = (
    """CREATE TABLE project_memory (
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        kind TEXT NOT NULL,
        title TEXT NOT NULL,
        rule_text TEXT NOT NULL,
        trigger_keywords_json TEXT NOT NULL,
        evidence_run_ids_json TEXT NOT NULL,
        origin TEXT NOT NULL,
        status TEXT NOT NULL,
        hit_count INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )""",
    "CREATE INDEX idx_project_memory_scope ON project_memory(project_id, status)",
    """CREATE VIRTUAL TABLE project_memory_fts USING fts5(
        memory_id UNINDEXED, project_id UNINDEXED, title, rule_text, tokenize='porter unicode61'
    )""",
    """CREATE TABLE project_memory_hits (
        memory_id TEXT NOT NULL REFERENCES project_memory(id),
        run_id TEXT NOT NULL REFERENCES runs(id),
        PRIMARY KEY (memory_id, run_id)
    )""",
    """CREATE TABLE playbooks (
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL REFERENCES projects(id),
        name TEXT NOT NULL,
        description TEXT NOT NULL,
        trigger_pattern TEXT NOT NULL,
        steps_json TEXT NOT NULL,
        source_run_id TEXT REFERENCES runs(id),
        status TEXT NOT NULL,
        times_used INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL
    )""",
    "CREATE INDEX idx_playbooks_project ON playbooks(project_id, created_at)",
    "CREATE INDEX idx_adaptations_project ON adaptations(project_id, kind, status, created_at)",
)


def migrate_learning(conn: sqlite3.Connection) -> None:
    for ddl in DDL:
        conn.execute(ddl)
    conn.execute("ALTER TABLE decisions ADD COLUMN review_at TEXT")
    conn.execute("ALTER TABLE decisions ADD COLUMN outcome_status TEXT NOT NULL DEFAULT 'pending'")
    conn.execute("ALTER TABLE decisions ADD COLUMN actual_outcome TEXT")
    conn.execute("ALTER TABLE decisions ADD COLUMN lessons_learned TEXT")

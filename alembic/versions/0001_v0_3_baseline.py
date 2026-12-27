"""Baseline v0.3 SQLite schema (SCHEMA_VERSION = 6).

Revision ID: 0001_v0_3_baseline
Revises:
Create Date: 2026-12-24 00:00:00

All DDL uses `IF NOT EXISTS` so upgrading an already-initialized v0.3 `omni.db` is idempotent.
`document_chunks_vec` (`sqlite-vec` `vec0`) depends on runtime `EMBEDDING_DIM` and remains owned
by `omni_bi.store.sqlite_base.SQLiteBase._init_schema()`.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime

import sqlalchemy as sa

from alembic import op

revision: str = "0001_v0_3_baseline"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_V0_3_SCHEMA_VERSION = 6
_DEFAULT_PROJECT_ID = "prj_default"

_BASELINE_SQLITE_DDL: tuple[str, ...] = (
    "CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    """CREATE TABLE IF NOT EXISTS projects (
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
    """CREATE TABLE IF NOT EXISTS project_sources (
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        source_id TEXT NOT NULL,
        source_kind TEXT NOT NULL CHECK(source_kind IN ('document', 'dataset')),
        linked_at TEXT NOT NULL,
        PRIMARY KEY (project_id, source_id)
    )""",
    """CREATE TABLE IF NOT EXISTS project_entities (
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        entity_id TEXT NOT NULL,
        linked_at TEXT NOT NULL,
        PRIMARY KEY (project_id, entity_id)
    )""",
    """CREATE TABLE IF NOT EXISTS adaptations (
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
    "CREATE INDEX IF NOT EXISTS idx_adaptations_project ON adaptations(project_id, kind, status, created_at)",
    """CREATE TABLE IF NOT EXISTS documents (
        id TEXT PRIMARY KEY,
        source_plugin TEXT NOT NULL,
        source_uri TEXT NOT NULL,
        title TEXT NOT NULL,
        content_md TEXT NOT NULL,
        content_hash TEXT NOT NULL UNIQUE,
        published_at TEXT,
        ingested_at TEXT NOT NULL,
        metadata_json TEXT NOT NULL DEFAULT '{}'
    )""",
    """CREATE VIRTUAL TABLE IF NOT EXISTS documents_fts USING fts5(
        doc_id UNINDEXED, title, content_md, tokenize='porter unicode61'
    )""",
    """CREATE TABLE IF NOT EXISTS datasets (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL UNIQUE,
        source_plugin TEXT NOT NULL,
        source_uri TEXT NOT NULL,
        blob_hash TEXT NOT NULL,
        row_count INTEGER NOT NULL,
        profile_json TEXT NOT NULL,
        ingested_at TEXT NOT NULL,
        metadata_json TEXT NOT NULL DEFAULT '{}'
    )""",
    """CREATE TABLE IF NOT EXISTS entities (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        entity_type TEXT NOT NULL,
        aliases_json TEXT NOT NULL DEFAULT '[]',
        source_doc_ids_json TEXT NOT NULL DEFAULT '[]'
    )""",
    """CREATE TABLE IF NOT EXISTS edges (
        id TEXT PRIMARY KEY,
        source_entity_id TEXT NOT NULL REFERENCES entities(id),
        target_entity_id TEXT NOT NULL REFERENCES entities(id),
        relation TEXT NOT NULL,
        evidence_doc_id TEXT NOT NULL REFERENCES documents(id),
        confidence REAL NOT NULL
    )""",
    f"""CREATE TABLE IF NOT EXISTS threads (
        id TEXT PRIMARY KEY,
        title TEXT NOT NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        project_id TEXT NOT NULL DEFAULT '{_DEFAULT_PROJECT_ID}'
    )""",
    "CREATE INDEX IF NOT EXISTS idx_threads_project ON threads(project_id)",
    f"""CREATE TABLE IF NOT EXISTS runs (
        id TEXT PRIMARY KEY,
        thread_id TEXT NOT NULL REFERENCES threads(id),
        prompt TEXT NOT NULL,
        status TEXT NOT NULL,
        budget_json TEXT NOT NULL,
        messages_json TEXT NOT NULL DEFAULT '[]',
        steps_used INTEGER NOT NULL DEFAULT 0,
        tokens_used INTEGER NOT NULL DEFAULT 0,
        tool_calls_used INTEGER NOT NULL DEFAULT 0,
        active_ms INTEGER NOT NULL DEFAULT 0,
        final_answer TEXT,
        error TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        provenance_json TEXT NOT NULL DEFAULT '{{}}',
        project_id TEXT NOT NULL DEFAULT '{_DEFAULT_PROJECT_ID}'
    )""",
    "CREATE INDEX IF NOT EXISTS idx_runs_project ON runs(project_id)",
    """CREATE TABLE IF NOT EXISTS run_events (
        run_id TEXT NOT NULL REFERENCES runs(id),
        seq INTEGER NOT NULL,
        event_type TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        created_at TEXT NOT NULL,
        PRIMARY KEY (run_id, seq)
    )""",
    """CREATE TABLE IF NOT EXISTS view_specs (
        id TEXT PRIMARY KEY,
        run_id TEXT NOT NULL REFERENCES runs(id),
        kind TEXT NOT NULL,
        title TEXT NOT NULL,
        spec_json TEXT NOT NULL,
        source_ids_json TEXT NOT NULL DEFAULT '[]',
        created_at TEXT NOT NULL,
        provenance_json TEXT NOT NULL DEFAULT '{}'
    )""",
    f"""CREATE TABLE IF NOT EXISTS decisions (
        id TEXT PRIMARY KEY,
        run_id TEXT NOT NULL REFERENCES runs(id),
        title TEXT NOT NULL,
        recommendation TEXT NOT NULL,
        rationale TEXT NOT NULL,
        confidence TEXT NOT NULL,
        assumptions_json TEXT NOT NULL DEFAULT '[]',
        options_json TEXT NOT NULL DEFAULT '[]',
        evidence_ids_json TEXT NOT NULL DEFAULT '[]',
        created_at TEXT NOT NULL,
        project_id TEXT NOT NULL DEFAULT '{_DEFAULT_PROJECT_ID}',
        review_at TEXT,
        outcome_status TEXT NOT NULL DEFAULT 'pending',
        actual_outcome TEXT,
        lessons_learned TEXT
    )""",
    "CREATE INDEX IF NOT EXISTS idx_decisions_project ON decisions(project_id)",
    """CREATE TABLE IF NOT EXISTS approvals (
        id TEXT PRIMARY KEY,
        run_id TEXT NOT NULL REFERENCES runs(id),
        action_plugin TEXT NOT NULL,
        action_args_json TEXT NOT NULL,
        args_digest TEXT NOT NULL,
        reason TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending',
        note TEXT,
        execution_status TEXT NOT NULL DEFAULT 'not_started',
        tool_call_id TEXT,
        decided_at TEXT,
        created_at TEXT NOT NULL
    )""",
    "CREATE TABLE IF NOT EXISTS workspace_settings (key TEXT PRIMARY KEY, value_json TEXT NOT NULL)",
    f"""CREATE TABLE IF NOT EXISTS semantic_entries (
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
        project_id TEXT NOT NULL DEFAULT '{_DEFAULT_PROJECT_ID}',
        UNIQUE(project_id, name)
    )""",
    """CREATE TABLE IF NOT EXISTS source_digests (
        id TEXT PRIMARY KEY,
        source_id TEXT NOT NULL UNIQUE,
        source_kind TEXT NOT NULL,
        digest_json TEXT NOT NULL,
        created_at TEXT NOT NULL,
        context_free INTEGER NOT NULL DEFAULT 0
    )""",
    """CREATE TABLE IF NOT EXISTS blocked_sources (
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL REFERENCES projects(id),
        original_url TEXT NOT NULL,
        attempted_at TEXT NOT NULL,
        payload TEXT NOT NULL,
        UNIQUE(project_id, original_url)
    )""",
    """CREATE TABLE IF NOT EXISTS canonical_entities (
        id TEXT PRIMARY KEY,
        schema_type TEXT NOT NULL,
        payload TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS statements (
        project_id TEXT NOT NULL REFERENCES projects(id),
        id TEXT NOT NULL,
        entity_id TEXT NOT NULL REFERENCES canonical_entities(id),
        prop TEXT NOT NULL,
        payload TEXT NOT NULL,
        PRIMARY KEY(project_id, id)
    )""",
    "CREATE INDEX IF NOT EXISTS statements_by_entity ON statements(project_id, entity_id, prop)",
    """CREATE TABLE IF NOT EXISTS entity_links (
        project_id TEXT NOT NULL REFERENCES projects(id),
        id TEXT NOT NULL,
        source_entity_id TEXT NOT NULL REFERENCES canonical_entities(id),
        target_entity_id TEXT NOT NULL REFERENCES canonical_entities(id),
        payload TEXT NOT NULL,
        PRIMARY KEY(project_id, id)
    )""",
    """CREATE TABLE IF NOT EXISTS resolution_judgements (
        project_id TEXT NOT NULL REFERENCES projects(id),
        entity_a TEXT NOT NULL,
        entity_b TEXT NOT NULL,
        payload TEXT NOT NULL,
        PRIMARY KEY(project_id, entity_a, entity_b)
    )""",
    """CREATE TABLE IF NOT EXISTS canvas_nodes (
        project_id TEXT NOT NULL REFERENCES projects(id),
        entity_id TEXT NOT NULL REFERENCES canonical_entities(id),
        payload TEXT NOT NULL,
        PRIMARY KEY(project_id, entity_id)
    )""",
    """CREATE TABLE IF NOT EXISTS transform_jobs (
        id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL REFERENCES projects(id),
        entity_id TEXT NOT NULL REFERENCES canonical_entities(id),
        status TEXT NOT NULL,
        payload TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS transform_job_events (
        job_id TEXT NOT NULL REFERENCES transform_jobs(id),
        seq INTEGER NOT NULL,
        payload TEXT NOT NULL,
        PRIMARY KEY(job_id, seq)
    )""",
    """CREATE TABLE IF NOT EXISTS transform_cache (
        cache_key TEXT PRIMARY KEY,
        payload_json TEXT NOT NULL,
        expires_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS project_memory (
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
    "CREATE INDEX IF NOT EXISTS idx_project_memory_scope ON project_memory(project_id, status)",
    """CREATE VIRTUAL TABLE IF NOT EXISTS project_memory_fts USING fts5(
        memory_id UNINDEXED, project_id UNINDEXED, title, rule_text, tokenize='porter unicode61'
    )""",
    """CREATE TABLE IF NOT EXISTS project_memory_hits (
        memory_id TEXT NOT NULL REFERENCES project_memory(id),
        run_id TEXT NOT NULL REFERENCES runs(id),
        PRIMARY KEY (memory_id, run_id)
    )""",
    """CREATE TABLE IF NOT EXISTS playbooks (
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
    "CREATE INDEX IF NOT EXISTS idx_playbooks_project ON playbooks(project_id, created_at)",
    """CREATE TABLE IF NOT EXISTS source_telemetry (
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        source_key TEXT NOT NULL,
        entity_type TEXT NOT NULL,
        total_calls INTEGER NOT NULL DEFAULT 0,
        success_calls INTEGER NOT NULL DEFAULT 0,
        blocked_calls INTEGER NOT NULL DEFAULT 0,
        cited_in_decisions INTEGER NOT NULL DEFAULT 0,
        avg_latency_ms REAL NOT NULL DEFAULT 0.0,
        reliability_score REAL NOT NULL DEFAULT 0.5,
        demoted INTEGER NOT NULL DEFAULT 0,
        weight_adaptation_id TEXT,
        updated_at TEXT NOT NULL,
        PRIMARY KEY (project_id, source_key, entity_type)
    )""",
    """CREATE TABLE IF NOT EXISTS source_call_observations (
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        observation_id TEXT NOT NULL,
        PRIMARY KEY (project_id, observation_id)
    )""",
    """CREATE TABLE IF NOT EXISTS source_evidence (
        project_id TEXT NOT NULL,
        source_id TEXT NOT NULL,
        source_key TEXT NOT NULL,
        PRIMARY KEY (project_id, source_id, source_key),
        FOREIGN KEY (project_id, source_id) REFERENCES project_sources(project_id, source_id)
            ON DELETE CASCADE
    )""",
    """CREATE TABLE IF NOT EXISTS source_decision_citations (
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        decision_id TEXT NOT NULL REFERENCES decisions(id) ON DELETE CASCADE,
        source_key TEXT NOT NULL,
        PRIMARY KEY (project_id, decision_id, source_key)
    )""",
)


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    if inspector.has_table("meta"):
        row = conn.execute(sa.text("SELECT value FROM meta WHERE key='schema_version'")).fetchone()
        if row is not None and int(row[0]) < _V0_3_SCHEMA_VERSION:
            raise RuntimeError(
                f"Existing database is at schema_version={row[0]}; open it once with v0.3 "
                "(`omni-bi` / `SQLiteStore`) to upgrade to v6 before running Alembic."
            )
    is_sqlite = conn.dialect.name == "sqlite"
    for stmt in _BASELINE_SQLITE_DDL:
        if not is_sqlite and "USING fts5(" in stmt:
            continue
        conn.execute(sa.text(stmt))
    now = datetime.now(UTC).isoformat()
    if is_sqlite:
        conn.execute(
            sa.text(
                "INSERT OR IGNORE INTO projects (id, name, created_at, updated_at) "
                "VALUES (:id, :name, :now, :now)"
            ),
            {"id": _DEFAULT_PROJECT_ID, "name": "Default Workspace", "now": now},
        )
        conn.execute(
            sa.text(
                "INSERT OR IGNORE INTO meta (key, value) VALUES ('schema_version', :ver)"
            ),
            {"ver": str(_V0_3_SCHEMA_VERSION)},
        )
    else:
        conn.execute(
            sa.text(
                "INSERT INTO projects (id, name, created_at, updated_at) "
                "VALUES (:id, :name, :now, :now) ON CONFLICT (id) DO NOTHING"
            ),
            {"id": _DEFAULT_PROJECT_ID, "name": "Default Workspace", "now": now},
        )
        conn.execute(
            sa.text(
                "INSERT INTO meta (key, value) VALUES ('schema_version', :ver) "
                "ON CONFLICT (key) DO NOTHING"
            ),
            {"ver": str(_V0_3_SCHEMA_VERSION)},
        )


def downgrade() -> None:
    raise NotImplementedError("Downgrading past 0001_v0_3_baseline is intentionally disabled.")

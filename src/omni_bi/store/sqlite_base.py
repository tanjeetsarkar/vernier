"""SQLite connection, schema creation, and the async-over-thread call helper."""

from __future__ import annotations

import asyncio
import sqlite3
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TypeVar

import sqlite_vec

from omni_bi.store.base import EmbeddingDimMismatchError as EmbeddingDimMismatchError
from omni_bi.store.sqlite_investigation_schema import migrate_investigation
from omni_bi.store.sqlite_learning_schema import migrate_learning
from omni_bi.store.sqlite_project_schema import migrate_projects

T = TypeVar("T")

SCHEMA_VERSION = 14

V2_1_BLUEPRINTS_SETTINGS_AND_USERS_STATEMENTS: tuple[str, ...] = (
    """CREATE TABLE IF NOT EXISTS report_blueprints (
        report_id TEXT PRIMARY KEY REFERENCES living_reports(report_id) ON DELETE CASCADE,
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        pack_id TEXT NOT NULL DEFAULT 'general',
        version INTEGER NOT NULL DEFAULT 1,
        max_slots INTEGER NOT NULL DEFAULT 10,
        slots_json TEXT NOT NULL,
        evolution_log TEXT NOT NULL DEFAULT '[]',
        updated_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP)
    )""",
    "CREATE INDEX IF NOT EXISTS idx_report_blueprints_project ON report_blueprints(project_id)",
    """CREATE TABLE IF NOT EXISTS report_version_diffs (
        id TEXT PRIMARY KEY,
        report_id TEXT NOT NULL REFERENCES living_reports(report_id) ON DELETE CASCADE,
        from_version INTEGER NOT NULL,
        to_version INTEGER NOT NULL,
        run_id TEXT,
        trigger_reason TEXT NOT NULL DEFAULT 'user_run',
        summary TEXT NOT NULL,
        block_diffs_json TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP),
        UNIQUE(report_id, from_version, to_version)
    )""",
    """CREATE TABLE IF NOT EXISTS runtime_settings (
        scope TEXT NOT NULL,
        category TEXT NOT NULL,
        key TEXT NOT NULL,
        value_json TEXT NOT NULL,
        updated_by TEXT,
        updated_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP),
        PRIMARY KEY (scope, category, key)
    )""",
    """CREATE TABLE IF NOT EXISTS llm_providers (
        provider_id TEXT PRIMARY KEY,
        display_name TEXT NOT NULL,
        kind TEXT NOT NULL,
        base_url TEXT,
        encrypted_api_key TEXT,
        models_json TEXT NOT NULL DEFAULT '[]',
        enabled INTEGER NOT NULL DEFAULT 1,
        updated_at TEXT NOT NULL DEFAULT (CURRENT_TIMESTAMP)
    )""",
)

V2_0_HARNESS_AND_SKILLS_STATEMENTS: tuple[str, ...] = (
    """CREATE TABLE IF NOT EXISTS plugins (
        plugin_id TEXT PRIMARY KEY,
        display_name TEXT NOT NULL,
        source_type TEXT NOT NULL,
        source_uri TEXT,
        active_version TEXT NOT NULL,
        active_sha256 TEXT NOT NULL,
        trust_tier TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'draft',
        scope TEXT NOT NULL DEFAULT 'project',
        project_id TEXT,
        manifest_json TEXT NOT NULL,
        approved_by TEXT,
        approved_at TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS skills (
        skill_id TEXT PRIMARY KEY,
        plugin_id TEXT NOT NULL REFERENCES plugins(plugin_id) ON DELETE CASCADE,
        name TEXT NOT NULL,
        description TEXT NOT NULL,
        version TEXT NOT NULL,
        bundle_sha256 TEXT NOT NULL,
        allowed_tools_json TEXT NOT NULL DEFAULT '[]',
        has_scripts INTEGER NOT NULL DEFAULT 0,
        has_hooks INTEGER NOT NULL DEFAULT 0,
        origin TEXT NOT NULL DEFAULT 'installed',
        status TEXT NOT NULL DEFAULT 'draft',
        scope TEXT NOT NULL DEFAULT 'project',
        project_id TEXT,
        skill_md TEXT NOT NULL,
        resources_json TEXT NOT NULL DEFAULT '[]',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS idx_skills_active_scope ON skills(status, scope, project_id)",
    """CREATE TABLE IF NOT EXISTS agent_memory (
        memory_id TEXT PRIMARY KEY,
        scope TEXT NOT NULL,
        owner_id TEXT NOT NULL,
        content TEXT NOT NULL DEFAULT '',
        char_limit INTEGER NOT NULL DEFAULT 2500,
        version INTEGER NOT NULL DEFAULT 1,
        updated_by TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        UNIQUE(scope, owner_id)
    )""",
    """CREATE TABLE IF NOT EXISTS run_checkpoints (
        run_id TEXT NOT NULL,
        step_index INTEGER NOT NULL,
        state TEXT NOT NULL,
        bundle_pins_json TEXT NOT NULL,
        frozen_memory_json TEXT NOT NULL,
        messages_json TEXT NOT NULL,
        observed_ids_json TEXT NOT NULL,
        observed_urls_json TEXT NOT NULL,
        steps_used INTEGER NOT NULL DEFAULT 0,
        tokens_used INTEGER NOT NULL DEFAULT 0,
        active_ms INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL,
        PRIMARY KEY (run_id, step_index)
    )""",
    """CREATE TABLE IF NOT EXISTS batch_jobs (
        batch_id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL,
        created_by TEXT NOT NULL,
        job_type TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'queued',
        total_items INTEGER NOT NULL,
        completed_items INTEGER NOT NULL DEFAULT 0,
        failed_items INTEGER NOT NULL DEFAULT 0,
        max_in_flight INTEGER NOT NULL DEFAULT 5,
        idempotency_key TEXT NOT NULL UNIQUE,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS batch_job_items (
        item_id TEXT PRIMARY KEY,
        batch_id TEXT NOT NULL REFERENCES batch_jobs(batch_id) ON DELETE CASCADE,
        item_index INTEGER NOT NULL,
        payload_json TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'queued',
        attempts INTEGER NOT NULL DEFAULT 0,
        max_retries INTEGER NOT NULL DEFAULT 3,
        run_id TEXT,
        result_json TEXT,
        error TEXT,
        updated_at TEXT NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS idx_batch_items_status ON batch_job_items(batch_id, status)",
)

V1_2_ADMIN_USERS_STATEMENTS: tuple[str, ...] = (
    """CREATE TABLE IF NOT EXISTS local_users (
        user_id TEXT PRIMARY KEY,
        email TEXT NOT NULL UNIQUE,
        password_hash TEXT NOT NULL,
        role TEXT NOT NULL,
        disabled INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )""",
)

V1_2_SESSION_AND_GOVERNANCE_STATEMENTS: tuple[str, ...] = (
    """CREATE TABLE IF NOT EXISTS audit_events (
        event_id TEXT PRIMARY KEY,
        timestamp TEXT NOT NULL,
        actor_id TEXT NOT NULL DEFAULT 'system',
        actor_role TEXT NOT NULL DEFAULT 'system',
        action TEXT NOT NULL,
        target_type TEXT NOT NULL DEFAULT '',
        target_id TEXT,
        project_id TEXT,
        outcome TEXT NOT NULL DEFAULT 'ok',
        details_json TEXT NOT NULL DEFAULT '{}'
    )""",
    "CREATE INDEX IF NOT EXISTS idx_audit_events_timestamp ON audit_events(timestamp)",
    "CREATE INDEX IF NOT EXISTS idx_audit_events_action ON audit_events(action, timestamp)",
    "CREATE INDEX IF NOT EXISTS idx_audit_events_actor ON audit_events(actor_id, timestamp)",
    """CREATE TABLE IF NOT EXISTS usage_telemetry (
        id TEXT PRIMARY KEY,
        timestamp TEXT NOT NULL,
        month TEXT NOT NULL,
        project_id TEXT REFERENCES projects(id),
        user_id TEXT NOT NULL DEFAULT 'local',
        run_id TEXT,
        event_kind TEXT NOT NULL DEFAULT 'llm',
        model TEXT,
        tier TEXT,
        prompt_tokens INTEGER NOT NULL DEFAULT 0,
        completion_tokens INTEGER NOT NULL DEFAULT 0,
        total_tokens INTEGER NOT NULL DEFAULT 0,
        estimated_cost_usd REAL NOT NULL DEFAULT 0.0,
        latency_ms INTEGER NOT NULL DEFAULT 0,
        metadata_json TEXT NOT NULL DEFAULT '{}'
    )""",
    "CREATE INDEX IF NOT EXISTS idx_usage_telemetry_project_month "
    "ON usage_telemetry(project_id, month)",
    "CREATE INDEX IF NOT EXISTS idx_usage_telemetry_user_month ON usage_telemetry(user_id, month)",
    "CREATE INDEX IF NOT EXISTS idx_usage_telemetry_timestamp ON usage_telemetry(timestamp)",
)

V1_1_INTELLIGENCE_STATEMENTS: tuple[str, ...] = (
    """CREATE TABLE IF NOT EXISTS living_reports (
        report_id TEXT PRIMARY KEY,
        project_id TEXT NOT NULL REFERENCES projects(id),
        title TEXT NOT NULL,
        subject TEXT NOT NULL,
        pack_id TEXT NOT NULL DEFAULT 'general',
        version INTEGER NOT NULL DEFAULT 1,
        covered_facets_json TEXT NOT NULL DEFAULT '[]',
        blocks_json TEXT NOT NULL DEFAULT '[]',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS idx_living_reports_project "
    "ON living_reports(project_id, updated_at)",
    """CREATE TABLE IF NOT EXISTS report_versions (
        report_id TEXT NOT NULL REFERENCES living_reports(report_id),
        version INTEGER NOT NULL,
        changed_block_ids_json TEXT NOT NULL DEFAULT '[]',
        blocks_json TEXT NOT NULL,
        patch_summary_json TEXT NOT NULL DEFAULT '[]',
        run_id TEXT,
        created_at TEXT NOT NULL,
        PRIMARY KEY (report_id, version)
    )""",
    """CREATE TABLE IF NOT EXISTS ontology_nodes (
        project_id TEXT NOT NULL REFERENCES projects(id),
        node_id TEXT NOT NULL,
        canonical_key TEXT NOT NULL,
        label TEXT NOT NULL,
        entity_type TEXT NOT NULL,
        aliases_json TEXT NOT NULL DEFAULT '[]',
        summary TEXT NOT NULL DEFAULT '',
        source_ids_json TEXT NOT NULL DEFAULT '[]',
        report_block_ids_json TEXT NOT NULL DEFAULT '[]',
        mention_count INTEGER NOT NULL DEFAULT 1,
        updated_at TEXT NOT NULL,
        PRIMARY KEY (project_id, node_id)
    )""",
    "CREATE INDEX IF NOT EXISTS idx_ontology_nodes_project_type "
    "ON ontology_nodes(project_id, entity_type)",
    "CREATE INDEX IF NOT EXISTS idx_ontology_nodes_canonical_key "
    "ON ontology_nodes(canonical_key)",
    """CREATE TABLE IF NOT EXISTS ontology_edges (
        project_id TEXT NOT NULL REFERENCES projects(id),
        edge_id TEXT NOT NULL,
        source_node_id TEXT NOT NULL,
        target_node_id TEXT NOT NULL,
        relation TEXT NOT NULL,
        evidence_quote TEXT NOT NULL DEFAULT '',
        source_id TEXT NOT NULL,
        confidence REAL NOT NULL DEFAULT 0.85,
        created_at TEXT NOT NULL,
        PRIMARY KEY (project_id, edge_id),
        FOREIGN KEY (project_id, source_node_id) REFERENCES ontology_nodes(project_id, node_id),
        FOREIGN KEY (project_id, target_node_id) REFERENCES ontology_nodes(project_id, node_id)
    )""",
    "CREATE INDEX IF NOT EXISTS idx_ontology_edges_source "
    "ON ontology_edges(project_id, source_node_id)",
    "CREATE INDEX IF NOT EXISTS idx_ontology_edges_target "
    "ON ontology_edges(project_id, target_node_id)",
    """CREATE TABLE IF NOT EXISTS thread_memory (
        thread_id TEXT PRIMARY KEY REFERENCES threads(id),
        project_id TEXT NOT NULL REFERENCES projects(id),
        rolling_summary TEXT NOT NULL DEFAULT '',
        summarized_up_to_turn INTEGER NOT NULL DEFAULT 0,
        updated_at TEXT NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS idx_thread_memory_project ON thread_memory(project_id)",
    """CREATE TABLE IF NOT EXISTS research_packs (
        pack_id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        description TEXT NOT NULL,
        trigger_keywords_json TEXT NOT NULL DEFAULT '[]',
        default_facets_json TEXT NOT NULL DEFAULT '[]',
        entity_types_json TEXT NOT NULL DEFAULT '[]',
        relation_types_json TEXT NOT NULL DEFAULT '[]',
        suggested_transforms_json TEXT NOT NULL DEFAULT '[]',
        enabled INTEGER NOT NULL DEFAULT 1,
        is_builtin INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )""",
)

DDL = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS documents (
    id TEXT PRIMARY KEY,
    source_plugin TEXT NOT NULL,
    source_uri TEXT NOT NULL,
    title TEXT NOT NULL,
    content_md TEXT NOT NULL,
    content_hash TEXT NOT NULL UNIQUE,
    published_at TEXT,
    ingested_at TEXT NOT NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}'
);

CREATE VIRTUAL TABLE IF NOT EXISTS documents_fts USING fts5(
    doc_id UNINDEXED, title, content_md, tokenize='porter unicode61'
);

CREATE TABLE IF NOT EXISTS datasets (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    source_plugin TEXT NOT NULL,
    source_uri TEXT NOT NULL,
    blob_hash TEXT NOT NULL,
    row_count INTEGER NOT NULL,
    profile_json TEXT NOT NULL,
    ingested_at TEXT NOT NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    active_snapshot_path TEXT
);

CREATE TABLE IF NOT EXISTS threads (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    thread_id TEXT NOT NULL REFERENCES threads(id),
    prompt TEXT NOT NULL,
    status TEXT NOT NULL,
    messages_json TEXT NOT NULL DEFAULT '[]',
    steps_used INTEGER NOT NULL DEFAULT 0,
    tokens_used INTEGER NOT NULL DEFAULT 0,
    tool_calls_used INTEGER NOT NULL DEFAULT 0,
    active_ms INTEGER NOT NULL DEFAULT 0,
    final_answer TEXT,
    error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    provenance_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS run_events (
    run_id TEXT NOT NULL REFERENCES runs(id),
    seq INTEGER NOT NULL,
    event_type TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (run_id, seq)
);

CREATE TABLE IF NOT EXISTS view_specs (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs(id),
    kind TEXT NOT NULL,
    title TEXT NOT NULL,
    spec_json TEXT NOT NULL,
    source_ids_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    provenance_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS decisions (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs(id),
    title TEXT NOT NULL,
    recommendation TEXT NOT NULL,
    rationale TEXT NOT NULL,
    confidence TEXT NOT NULL,
    assumptions_json TEXT NOT NULL DEFAULT '[]',
    options_json TEXT NOT NULL DEFAULT '[]',
    evidence_ids_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS approvals (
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
);

CREATE TABLE IF NOT EXISTS workspace_settings (key TEXT PRIMARY KEY, value_json TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS semantic_entries (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    name TEXT NOT NULL UNIQUE,
    description TEXT NOT NULL,
    dataset_name TEXT,
    sql_expression TEXT,
    synonyms_json TEXT NOT NULL DEFAULT '[]',
    endorsed INTEGER NOT NULL DEFAULT 1,
    source_run_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS source_digests (
    id TEXT PRIMARY KEY,
    source_id TEXT NOT NULL UNIQUE,
    source_kind TEXT NOT NULL,
    digest_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


# Columns added after v0.1. `CREATE TABLE IF NOT EXISTS` never alters an existing table, so
# older databases get them via ALTER TABLE (appended last, matching the fresh-DDL order).
COLUMN_MIGRATIONS: tuple[tuple[str, str, str], ...] = (
    ("runs", "provenance_json", "TEXT NOT NULL DEFAULT '{}'"),
    ("view_specs", "provenance_json", "TEXT NOT NULL DEFAULT '{}'"),
    ("datasets", "active_snapshot_path", "TEXT"),
)


class SQLiteBase:
    """Owns one connection guarded by a lock; async methods run blocking work in a thread."""

    def __init__(self, path: Path | str, embedding_dim: int = 768) -> None:
        self.embedding_dim = embedding_dim
        self._lock = threading.RLock()
        if isinstance(path, Path):
            path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.enable_load_extension(True)
        sqlite_vec.load(self._conn)
        self._conn.enable_load_extension(False)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.execute("PRAGMA busy_timeout=5000")
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(DDL)
            row = self._conn.execute("SELECT value FROM meta WHERE key='embedding_dim'").fetchone()
            if row is None:
                self._conn.execute(
                    "INSERT INTO meta(key, value) VALUES ('embedding_dim', ?)",
                    (str(self.embedding_dim),),
                )
            elif int(row["value"]) != self.embedding_dim:
                raise EmbeddingDimMismatchError(
                    f"database uses EMBEDDING_DIM={row['value']} but {self.embedding_dim} is configured"
                )
            self._tx(self._migrate)
            self._conn.execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS document_chunks_vec USING vec0("
                "chunk_id TEXT PRIMARY KEY, doc_id TEXT, +chunk_text TEXT, "
                f"embedding FLOAT[{int(self.embedding_dim)}] distance_metric=cosine)"
            )

    @staticmethod
    def _migrate(conn: sqlite3.Connection) -> None:
        row = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        version = int(row["value"]) if row is not None else 0
        if version > SCHEMA_VERSION:
            raise RuntimeError(f"SQLite schema {version} is newer than supported {SCHEMA_VERSION}")
        if version == SCHEMA_VERSION:
            return
        for table, column, decl in COLUMN_MIGRATIONS:
            existing = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
            if column not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")
        if version < 3:
            migrate_projects(conn)
        if version < 4:
            conn.execute(
                """CREATE TABLE blocked_sources (
                    id TEXT PRIMARY KEY,
                    project_id TEXT NOT NULL REFERENCES projects(id),
                    original_url TEXT NOT NULL,
                    attempted_at TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    UNIQUE(project_id, original_url)
                )"""
            )
        if version < 5:
            migrate_investigation(conn)
        if version < 6:
            from omni_bi.store.sqlite_telemetry import migrate_telemetry

            migrate_learning(conn)
            migrate_telemetry(conn)
        if version < 7:
            existing = {r["name"] for r in conn.execute("PRAGMA table_info(datasets)")}
            if "active_snapshot_path" not in existing:
                conn.execute("ALTER TABLE datasets ADD COLUMN active_snapshot_path TEXT")
        if version < 8:
            existing = {r["name"] for r in conn.execute("PRAGMA table_info(runs)")}
            if "budget_json" in existing:
                conn.execute("ALTER TABLE runs DROP COLUMN budget_json")
        if version < 9:
            for statement in V1_1_INTELLIGENCE_STATEMENTS:
                conn.execute(statement)
        if version < 10:
            existing_proj_cols = {
                r["name"] for r in conn.execute("PRAGMA table_info(projects)")
            }
            if "last_active_thread_id" not in existing_proj_cols:
                conn.execute("ALTER TABLE projects ADD COLUMN last_active_thread_id TEXT")
            if "last_stage_mode" not in existing_proj_cols:
                conn.execute(
                    "ALTER TABLE projects ADD COLUMN last_stage_mode TEXT NOT NULL DEFAULT 'report'"
                )
            for statement in V1_2_SESSION_AND_GOVERNANCE_STATEMENTS:
                conn.execute(statement)
            conn.execute(
                """UPDATE projects
                SET last_active_thread_id = (
                    SELECT t.id FROM threads t
                    WHERE t.project_id = projects.id
                    ORDER BY t.updated_at DESC, t.id DESC
                    LIMIT 1
                )
                WHERE last_active_thread_id IS NULL"""
            )
        if version < 11:
            existing_proj_cols = {
                r["name"] for r in conn.execute("PRAGMA table_info(projects)")
            }
            if "monthly_token_budget" not in existing_proj_cols:
                conn.execute("ALTER TABLE projects ADD COLUMN monthly_token_budget INTEGER")
            for statement in V1_2_ADMIN_USERS_STATEMENTS:
                conn.execute(statement)
        if version < 12:
            for statement in V2_0_HARNESS_AND_SKILLS_STATEMENTS:
                conn.execute(statement)
        if version < 13:
            for statement in V2_1_BLUEPRINTS_SETTINGS_AND_USERS_STATEMENTS:
                conn.execute(statement)
            existing_user_cols = {
                r["name"] for r in conn.execute("PRAGMA table_info(local_users)")
            }
            if "monthly_token_limit" not in existing_user_cols:
                conn.execute("ALTER TABLE local_users ADD COLUMN monthly_token_limit INTEGER")
            if "monthly_usd_limit" not in existing_user_cols:
                conn.execute("ALTER TABLE local_users ADD COLUMN monthly_usd_limit REAL")
            if "default_model_id" not in existing_user_cols:
                conn.execute("ALTER TABLE local_users ADD COLUMN default_model_id TEXT")
            if "preferences_json" not in existing_user_cols:
                conn.execute(
                    "ALTER TABLE local_users ADD COLUMN preferences_json TEXT NOT NULL DEFAULT '{}'"
                )
        if version < 14:
            conn.execute("DROP TABLE IF EXISTS edges")
            conn.execute("DROP TABLE IF EXISTS entities")
        conn.execute(
            "INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', ?)",
            (str(SCHEMA_VERSION),),
        )

    async def _call(self, fn: Callable[..., T], *args: Any) -> T:
        def locked() -> T:
            with self._lock:
                return fn(*args)

        return await asyncio.to_thread(locked)

    async def _call_tx(self, fn: Callable[[sqlite3.Connection], T]) -> T:
        return await asyncio.to_thread(self._tx, fn)

    def _tx(self, fn: Callable[[sqlite3.Connection], T]) -> T:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                result = fn(self._conn)
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            self._conn.execute("COMMIT")
            return result

    async def ping(self) -> bool:
        row = await self._call(lambda: self._conn.execute("SELECT 1").fetchone())
        return row is not None and int(row[0]) == 1

    async def set_worker_heartbeat(self, timestamp: datetime) -> None:
        value = timestamp.astimezone(UTC).isoformat()
        await self._call(
            lambda: self._conn.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES ('worker_heartbeat', ?)",
                (value,),
            )
        )

    async def get_worker_heartbeat(self) -> datetime | None:
        row = await self._call(
            lambda: self._conn.execute(
                "SELECT value FROM meta WHERE key='worker_heartbeat'"
            ).fetchone()
        )
        if row is None:
            return None
        return datetime.fromisoformat(str(row["value"]))

    async def close(self) -> None:
        with self._lock:
            self._conn.close()

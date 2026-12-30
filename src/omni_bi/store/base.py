"""Storage protocols. Code outside `store/` depends only on these interfaces, never on drivers."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Literal, Protocol

from pydantic import BaseModel

from omni_bi.acquisition_models import BlockedSource
from omni_bi.learning_models import (
    DecisionOutcomeInput,
    Playbook,
    ProjectMemoryEntry,
    ReviewAction,
    SqlFailureKind,
)
from omni_bi.models import (
    ApprovalRequest,
    ColumnProfile,
    Dataset,
    Decision,
    Document,
    Edge,
    Entity,
    EventType,
    ExecutionStatus,
    Run,
    RunEvent,
    SearchHit,
    SemanticEntry,
    SemanticKind,
    SourceDigest,
    Thread,
    ThreadMemory,
    ViewSpec,
    WorkspaceSettings,
)
from omni_bi.ontology.schema import CrossProjectLink, OntologyEdge, OntologyNode
from omni_bi.pipeline.models import DlqRecord, PipelineRun, SyncSchedule
from omni_bi.plugins.packs import ResearchPack
from omni_bi.plugins.skill_models import (
    PluginRecord,
    PluginStatus,
    ScopeKind,
    SkillSpec,
    SkillStatus,
)
from omni_bi.project_models import (
    DEFAULT_PROJECT_ID,
    AdaptationRecord,
    AdaptationStatus,
    Project,
    ProjectNameDraft,
    ProjectPatch,
    ProjectSourceKind,
    ProjectStatus,
    ProjectSummary,
    StageMode,
)
from omni_bi.reports.models import LivingReport, ReportVersionSummary
from omni_bi.watch_models import Watch
from vernier_contracts.batches import BatchJobCounts
from vernier_contracts.jobs import BatchJob, BatchJobStatus, SubJob, SubJobStatus
from vernier_contracts.reports_v2 import ReportBlueprint, ReportVersionDiff


class SqlSecurityError(ValueError):
    """Raised when analytical SQL is not a single read-only SELECT."""


class SqlQueryError(ValueError):
    """Raised when valid read-only SQL fails to execute (unknown table/column, type error...)."""

    def __init__(self, message: str, *, kind: SqlFailureKind | None = None) -> None:
        super().__init__(message)
        self.kind: SqlFailureKind | None = kind


class SqlTimeoutError(TimeoutError):
    """Raised when analytical SQL exceeds its time limit and was interrupted."""


class DuplicateNameError(ValueError):
    """Raised when a uniquely named record (e.g. a semantic entry) already uses that name."""


class ProjectNotFoundError(LookupError):
    """No project exists with that ID."""


class ProjectConflictError(ValueError):
    """The project's current state does not allow this change."""


class SourceNotFoundError(LookupError):
    """No source exists with that ID."""


class EmbeddingDimMismatchError(RuntimeError):
    """The database was created with a different EMBEDDING_DIM than configured."""


class SqlResult(BaseModel):
    columns: list[str]
    rows: list[list[Any]]
    row_count: int
    truncated: bool


class Chunk(BaseModel):
    chunk_id: str
    text: str
    embedding: list[float]


class MetadataStore(Protocol):
    """Transactional metadata, knowledge, and run state."""

    async def close(self) -> None: ...
    async def ping(self) -> bool: ...
    async def set_worker_heartbeat(self, timestamp: datetime) -> None: ...
    async def get_worker_heartbeat(self) -> datetime | None: ...

    # Projects
    async def create_project(self, name: str | None = None) -> ProjectSummary: ...
    async def get_project(self, project_id: str) -> ProjectSummary | None: ...
    async def list_projects(self, status: ProjectStatus | None = None) -> list[ProjectSummary]: ...
    async def patch_project(self, project_id: str, patch: ProjectPatch) -> ProjectSummary: ...
    async def link_project_source(self, project_id: str, source_id: str) -> ProjectSourceKind: ...
    async def unlink_project_source(self, project_id: str, source_id: str) -> bool: ...
    async def get_project_naming_inputs(
        self, project_id: str
    ) -> tuple[Project, list[Run], bool]: ...
    async def apply_project_name(
        self, expected: Project, draft: ProjectNameDraft, *, refine: bool, run_ids: list[str]
    ) -> bool: ...
    async def list_project_renames(self, project_id: str) -> list[AdaptationRecord]: ...
    async def rollback_project_rename(
        self, adaptation_id: str, *, project_id: str | None = None
    ) -> AdaptationRecord | None: ...
    async def get_project_state(self, project_id: str) -> tuple[str | None, StageMode]: ...
    async def patch_project_state(
        self,
        project_id: str,
        *,
        active_thread_id: str | None = None,
        update_active_thread: bool = False,
        stage_mode: StageMode | None = None,
    ) -> tuple[str | None, StageMode]: ...

    # Learning
    async def add_learned_memory(
        self, entry: ProjectMemoryEntry, audit: AdaptationRecord
    ) -> bool: ...
    async def active_memory(
        self, project_id: str, keywords: list[str], limit: int
    ) -> list[ProjectMemoryEntry]: ...
    async def mark_memory_used(self, run_id: str, ids: list[str]) -> None: ...
    async def list_adaptations(
        self, project_id: str, status: AdaptationStatus | None = None
    ) -> list[AdaptationRecord]: ...
    async def review_learning(
        self, project_id: str, adaptation_id: str, action: ReviewAction, *, promote: bool = False
    ) -> AdaptationRecord | None: ...
    async def draft_playbook(self, playbook: Playbook, audit: AdaptationRecord) -> bool: ...
    async def list_playbooks(self, project_id: str) -> list[Playbook]: ...
    async def playbook_action(
        self, project_id: str, playbook_id: str, *, activate: bool
    ) -> Playbook: ...
    async def count_playbook_use(self, project_id: str, playbook_id: str) -> None: ...
    async def save_decision_outcome(
        self, project_id: str, decision_id: str, outcome: DecisionOutcomeInput
    ) -> tuple[Decision, bool]: ...
    async def refresh_working_brief(self, project_id: str) -> None: ...

    async def save_blocked_source(self, source: BlockedSource) -> BlockedSource: ...
    async def list_blocked_sources(self, project_id: str) -> list[BlockedSource]: ...
    async def get_blocked_source(self, project_id: str, source_id: str) -> BlockedSource | None: ...
    async def save_manual_clip(
        self, project_id: str, source_id: str, document: Document, clip_sha256: str
    ) -> BlockedSource: ...

    # Knowledge
    async def add_document(
        self,
        doc: Document,
        chunks: list[Chunk] | None = None,
        *,
        project_id: str = DEFAULT_PROJECT_ID,
    ) -> bool: ...
    async def get_document(
        self, doc_id: str, *, project_id: str = DEFAULT_PROJECT_ID
    ) -> Document | None: ...
    async def get_document_by_hash(
        self, content_hash: str, *, project_id: str = DEFAULT_PROJECT_ID
    ) -> Document | None: ...
    async def list_documents(
        self, limit: int = 50, offset: int = 0, *, project_id: str = DEFAULT_PROJECT_ID
    ) -> list[Document]: ...
    async def count_documents(self, *, project_id: str = DEFAULT_PROJECT_ID) -> int: ...
    async def search_documents(
        self,
        query: str,
        embedding: list[float] | None = None,
        limit: int = 8,
        *,
        project_id: str = DEFAULT_PROJECT_ID,
    ) -> list[SearchHit]: ...
    async def add_dataset(self, ds: Dataset, *, project_id: str = DEFAULT_PROJECT_ID) -> None: ...
    async def get_dataset(
        self, ds_id: str, *, project_id: str = DEFAULT_PROJECT_ID
    ) -> Dataset | None: ...
    async def get_dataset_by_blob(self, blob_hash: str) -> Dataset | None: ...
    async def get_dataset_by_name(self, name: str) -> Dataset | None: ...
    async def list_datasets(self, *, project_id: str = DEFAULT_PROJECT_ID) -> list[Dataset]: ...
    async def update_dataset_snapshot(
        self,
        ds_id: str,
        *,
        active_snapshot_path: str,
        blob_hash: str,
        row_count: int,
        columns: list[ColumnProfile],
        metadata: dict[str, Any] | None = None,
    ) -> Dataset | None: ...

    # Threads / runs / events
    async def create_thread(
        self, title: str, *, project_id: str = DEFAULT_PROJECT_ID
    ) -> Thread: ...
    async def get_thread(self, thread_id: str) -> Thread | None: ...
    async def list_threads(self, *, project_id: str = DEFAULT_PROJECT_ID) -> list[Thread]: ...
    async def create_run(self, run: Run) -> None: ...
    async def get_run(self, run_id: str) -> Run | None: ...
    async def list_runs(self, thread_id: str) -> list[Run]: ...
    async def update_run(self, run_id: str, **fields: Any) -> Run: ...
    async def get_run_messages(self, run_id: str) -> list[dict[str, Any]]: ...
    async def set_run_messages(self, run_id: str, messages: list[dict[str, Any]]) -> None: ...
    async def append_event(
        self, run_id: str, event_type: EventType, payload: dict[str, Any]
    ) -> RunEvent: ...
    async def list_events(self, run_id: str, after_seq: int = 0) -> list[RunEvent]: ...
    async def recover_interrupted_runs(self) -> list[str]: ...

    # Artifacts
    async def add_view(self, view: ViewSpec) -> None: ...
    async def get_view(self, view_id: str, *, project_id: str | None = None) -> ViewSpec | None: ...
    async def list_views(self, run_id: str | None = None) -> list[ViewSpec]: ...
    async def add_decision(self, decision: Decision) -> None: ...
    async def get_decision(self, decision_id: str) -> Decision | None: ...
    async def list_decisions(
        self, run_id: str | None = None, *, project_id: str = DEFAULT_PROJECT_ID
    ) -> list[Decision]: ...

    # Approvals
    async def create_approval(self, approval: ApprovalRequest) -> None: ...
    async def get_approval(self, approval_id: str) -> ApprovalRequest | None: ...
    async def list_approvals(
        self, status: str | None = None, run_id: str | None = None, *, project_id: str | None = None
    ) -> list[ApprovalRequest]: ...
    async def resolve_approval(
        self, approval_id: str, status: Literal["approved", "rejected"], note: str
    ) -> bool: ...
    async def claim_approval_execution(self, approval_id: str) -> bool: ...
    async def set_approval_execution(self, approval_id: str, status: ExecutionStatus) -> None: ...

    # Workspace policy
    async def get_workspace_settings(self) -> WorkspaceSettings: ...
    async def set_workspace_settings(self, settings: WorkspaceSettings) -> None: ...

    # Semantic layer (names are unique per scope; lists are sorted for prompt stability)
    async def add_semantic_entry(self, entry: SemanticEntry) -> None: ...
    async def get_semantic_entry(self, entry_id: str) -> SemanticEntry | None: ...
    async def get_semantic_entry_by_name(
        self, name: str, *, project_id: str = DEFAULT_PROJECT_ID
    ) -> SemanticEntry | None: ...
    async def list_semantic_entries(
        self,
        kind: SemanticKind | None = None,
        dataset_name: str | None = None,
        endorsed_only: bool = False,
        *,
        project_id: str = DEFAULT_PROJECT_ID,
        include_global: bool = False,
    ) -> list[SemanticEntry]: ...
    async def update_semantic_entry(self, entry_id: str, **fields: Any) -> SemanticEntry | None: ...
    async def delete_semantic_entry(self, entry_id: str) -> bool: ...

    # Auto-digests (one per source; newest first)
    async def upsert_digest(self, digest: SourceDigest) -> None: ...
    async def get_digest(
        self, source_id: str, *, project_id: str = DEFAULT_PROJECT_ID
    ) -> SourceDigest | None: ...
    async def list_recent_digests(
        self, limit: int = 5, *, project_id: str = DEFAULT_PROJECT_ID
    ) -> list[SourceDigest]: ...

    # Medallion pipeline runs, sync schedules, and DLQ
    async def create_pipeline_run(self, run: PipelineRun) -> PipelineRun: ...
    async def get_pipeline_run(self, run_id: str) -> PipelineRun | None: ...
    async def get_pipeline_run_by_idempotency_key(
        self, idempotency_key: str
    ) -> PipelineRun | None: ...
    async def update_pipeline_run(self, run_id: str, **fields: Any) -> PipelineRun: ...
    async def list_pipeline_runs(
        self,
        *,
        project_id: str | None = None,
        source_id: str | None = None,
        limit: int = 50,
    ) -> list[PipelineRun]: ...
    async def upsert_sync_schedule(self, schedule: SyncSchedule) -> SyncSchedule: ...
    async def get_sync_schedule(self, schedule_id: str) -> SyncSchedule | None: ...
    async def get_sync_schedule_by_source(
        self, project_id: str, source_id: str
    ) -> SyncSchedule | None: ...
    async def list_sync_schedules(
        self, *, project_id: str | None = None, enabled_only: bool = False
    ) -> list[SyncSchedule]: ...
    async def update_sync_schedule_cursor(
        self,
        schedule_id: str,
        cursor_state_json: str,
        *,
        last_run_at: datetime | None = None,
        next_run_at: datetime | None = None,
    ) -> SyncSchedule | None: ...
    async def add_dlq_records(self, records: list[DlqRecord]) -> int: ...
    async def get_dlq_record(self, dlq_id: str) -> DlqRecord | None: ...
    async def list_dlq_records(
        self,
        *,
        source_id: str | None = None,
        pipeline_run_id: str | None = None,
        replayed: bool | None = None,
        limit: int = 100,
    ) -> list[DlqRecord]: ...
    async def mark_dlq_replayed(self, dlq_id: str) -> DlqRecord | None: ...

    # Recurring watches
    async def create_watch(self, watch: Watch) -> Watch: ...
    async def get_watch(self, watch_id: str) -> Watch | None: ...
    async def list_watches(
        self,
        *,
        project_id: str | None = None,
        source_id: str | None = None,
        decision_id: str | None = None,
        enabled_only: bool = False,
    ) -> list[Watch]: ...
    async def list_due_watches(self, now: datetime) -> list[Watch]: ...
    async def update_watch(self, watch_id: str, **fields: Any) -> Watch | None: ...
    async def delete_watch(self, watch_id: str) -> bool: ...

    # Security: project RBAC memberships & encrypted secret overrides
    async def set_project_membership(
        self, project_id: str, subject: str, role: str, created_at: datetime
    ) -> None: ...
    async def get_project_membership(self, project_id: str, subject: str) -> str | None: ...
    async def list_project_memberships(self, project_id: str) -> list[dict[str, str]]: ...
    async def delete_project_membership(self, project_id: str, subject: str) -> bool: ...
    async def put_encrypted_secret(
        self, scope: str, key: str, ciphertext: str, updated_at: datetime
    ) -> None: ...
    async def get_encrypted_secret(self, scope: str, key: str) -> str | None: ...
    async def list_encrypted_secret_keys(self, scope: str) -> list[dict[str, str]]: ...
    async def delete_encrypted_secret(self, scope: str, key: str) -> bool: ...

    # Living multi-block reports
    async def save_living_report(
        self,
        report: LivingReport,
        *,
        changed_block_ids: list[str] | None = None,
        patch_summary: list[dict[str, Any]] | None = None,
        run_id: str | None = None,
    ) -> LivingReport: ...
    async def get_latest_report(self, project_id: str) -> LivingReport | None: ...
    async def get_report_by_id(
        self, report_id: str, *, project_id: str | None = None
    ) -> LivingReport | None: ...
    async def list_report_versions(self, report_id: str) -> list[ReportVersionSummary]: ...
    async def get_report_version(self, report_id: str, version: int) -> LivingReport | None: ...
    async def get_report_blueprint(self, project_id: str) -> ReportBlueprint | None: ...
    async def save_report_blueprint(self, blueprint: ReportBlueprint) -> ReportBlueprint: ...
    async def save_report_with_blueprint_and_diff(
        self,
        report: LivingReport,
        blueprint: ReportBlueprint,
        diff: ReportVersionDiff | None = None,
        *,
        changed_block_ids: list[str] | None = None,
        patch_summary: list[dict[str, Any]] | None = None,
        run_id: str | None = None,
    ) -> LivingReport: ...
    async def get_report_version_diff(
        self, report_id: str, from_version: int, to_version: int
    ) -> ReportVersionDiff | None: ...
    async def get_report_version_diff_by_id(
        self, diff_id: str, *, project_id: str
    ) -> ReportVersionDiff | None: ...
    async def list_report_version_diffs(
        self, report_id: str, *, limit: int = 30
    ) -> list[ReportVersionDiff]: ...
    async def update_diff_suggestion_status(
        self, diff_id: str, slot_id: str, status: Literal["applied", "dismissed"]
    ) -> ReportVersionDiff | None: ...

    # Domain ontology & rolling thread memory
    async def upsert_ontology_graph(
        self,
        project_id: str,
        nodes: list[OntologyNode],
        edges: list[OntologyEdge],
    ) -> tuple[int, int, int]: ...
    async def list_ontology_nodes(
        self, project_id: str, *, entity_types: list[str] | None = None
    ) -> list[OntologyNode]: ...
    async def list_ontology_edges(self, project_id: str) -> list[OntologyEdge]: ...
    async def get_ontology_node(self, project_id: str, node_id: str) -> OntologyNode | None: ...
    async def find_cross_project_nodes(
        self, exclude_project_id: str, canonical_keys: list[str]
    ) -> list[CrossProjectLink]: ...
    async def get_thread_memory(self, thread_id: str) -> ThreadMemory | None: ...
    async def upsert_thread_memory(self, memory: ThreadMemory) -> ThreadMemory: ...

    # Research packs (M10 Extensions Catalog)
    async def list_research_packs(self) -> list[ResearchPack]: ...
    async def get_research_pack(self, pack_id: str) -> ResearchPack | None: ...
    async def upsert_research_pack(self, pack: ResearchPack) -> ResearchPack: ...

    # Universal plugins & runtime skills (v2.0 Phase 4)
    async def upsert_plugin(
        self, record: PluginRecord, skills: list[SkillSpec] | None = None
    ) -> PluginRecord: ...
    async def get_plugin(self, plugin_id: str) -> PluginRecord | None: ...
    async def list_plugins(
        self,
        *,
        scope: ScopeKind | None = None,
        project_id: str | None = None,
        status: PluginStatus | None = None,
    ) -> list[PluginRecord]: ...
    async def update_plugin_status(
        self,
        plugin_id: str,
        status: PluginStatus,
        *,
        skill_status: SkillStatus | None = None,
        approved_by: str | None = None,
        approved_at: datetime | None = None,
    ) -> PluginRecord | None: ...
    async def delete_plugin(self, plugin_id: str) -> bool: ...
    async def list_skills(
        self,
        *,
        project_id: str | None = None,
        status: SkillStatus | None = None,
        plugin_id: str | None = None,
    ) -> list[SkillSpec]: ...
    async def get_skill(
        self, skill_id: str, *, project_id: str | None = None
    ) -> SkillSpec | None: ...

    # Bulk orchestration batches (v2.0 Phase 5)
    async def create_batch_job(
        self, job: BatchJob, items: list[SubJob]
    ) -> tuple[BatchJob, list[SubJob], bool]: ...
    async def get_batch_job(self, batch_id: str, project_id: str) -> BatchJob | None: ...
    async def list_batch_jobs(
        self, project_id: str, *, status: BatchJobStatus | None = None
    ) -> list[BatchJob]: ...
    async def list_batch_items(
        self, batch_id: str, *, status: SubJobStatus | None = None, limit: int = 500
    ) -> list[SubJob]: ...
    async def get_batch_counts(self, batch_id: str) -> BatchJobCounts: ...
    async def claim_batch_item(self, item_id: str) -> tuple[SubJob | None, bool]: ...
    async def complete_batch_item(
        self,
        item_id: str,
        *,
        run_id: str | None = None,
        result_json: dict[str, Any] | None = None,
    ) -> BatchJob | None: ...
    async def fail_batch_item(
        self, item_id: str, *, error: str, retryable: bool = True
    ) -> tuple[SubJob | None, BatchJob | None]: ...
    async def cancel_batch_job(self, batch_id: str, project_id: str) -> BatchJob | None: ...

    # Governance: local users, project token budgets, audit log, and usage telemetry (M14 / v2.1)
    async def create_local_user(
        self,
        email: str,
        password_hash: str,
        role: str,
        *,
        monthly_token_limit: int | None = None,
        monthly_usd_limit: float | None = None,
        default_model_id: str | None = None,
        preferences: dict[str, Any] | None = None,
    ) -> dict[str, Any]: ...
    async def get_local_user_by_id(self, user_id: str) -> dict[str, Any] | None: ...
    async def get_local_user_by_email(self, email: str) -> dict[str, Any] | None: ...
    async def update_local_user(
        self,
        user_id: str,
        *,
        role: Any = ...,
        disabled: Any = ...,
        password_hash: Any = ...,
        monthly_token_limit: Any = ...,
        monthly_usd_limit: Any = ...,
        default_model_id: Any = ...,
        preferences: Any = ...,
    ) -> dict[str, Any] | None: ...
    async def count_active_admins(self) -> int: ...
    async def set_local_user_role(self, email: str, role: str) -> dict[str, Any] | None: ...
    async def list_local_users(self) -> list[dict[str, Any]]: ...
    async def sum_user_usage_for_month(self, user_id: str, month: str) -> tuple[int, float]: ...
    async def list_user_usage_by_month(self, month: str) -> dict[str, tuple[int, float]]: ...

    # Runtime settings, encrypted LLM providers, and bounded agent memory (v2.1)
    async def get_runtime_settings(self, scope: str, category: str) -> dict[str, Any]: ...
    async def upsert_runtime_settings(
        self,
        scope: str,
        category: str,
        values: dict[str, Any],
        *,
        updated_by: str | None = None,
    ) -> None: ...
    async def list_llm_providers(self) -> list[dict[str, Any]]: ...
    async def get_llm_provider(self, provider_id: str) -> dict[str, Any] | None: ...
    async def upsert_llm_provider(self, row: dict[str, Any]) -> dict[str, Any]: ...
    async def delete_llm_provider(self, provider_id: str) -> bool: ...
    async def get_agent_memory(self, scope: str, owner_id: str) -> dict[str, Any] | None: ...
    async def upsert_agent_memory(
        self,
        scope: str,
        owner_id: str,
        content: str,
        *,
        char_limit: int,
        updated_by: str,
    ) -> dict[str, Any]: ...
    async def get_project_monthly_budget(self, project_id: str) -> int | None: ...
    async def set_project_monthly_budget(self, project_id: str, tokens: int | None) -> bool: ...
    async def append_audit_event(self, event: Any) -> None: ...
    async def list_audit_events(
        self,
        *,
        action: str | None = None,
        actor_id: str | None = None,
        project_id: str | None = None,
        since: str | None = None,
        limit: int = 100,
    ) -> list[Any]: ...
    async def append_usage_event(self, event: Any) -> None: ...
    async def sum_project_tokens_for_month(self, project_id: str, month: str) -> int: ...
    async def summarize_usage(
        self,
        *,
        month: str,
        default_project_monthly_tokens: int,
        warn_at_percent: int,
        models: dict[str, str],
        project_id: str | None = None,
    ) -> Any: ...


class AnalyticsStore(Protocol):
    """Columnar analytics over registered datasets."""

    async def register_file(self, path: Path, name: str, fmt: str) -> tuple[int, list[Any]]: ...
    async def execute_readonly_sql(
        self, sql: str, row_limit: int = 500, timeout_seconds: float = 10.0
    ) -> SqlResult: ...
    async def list_tables(self) -> list[str]: ...
    async def close(self) -> None: ...


class BlobStore(Protocol):
    """Content-addressed raw artifact storage."""

    def put_bytes(self, data: bytes) -> str: ...
    def put_file(self, path: Path) -> str: ...
    def path_for(self, blob_hash: str) -> Path: ...
    def exists(self, blob_hash: str) -> bool: ...

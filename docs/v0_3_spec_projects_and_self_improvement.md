# V0_3_SPEC_PROJECTS_AND_SELF_IMPROVEMENT.md — Vernier (`omni-bi`) v0.3 Part 1

This specification defines the **Project Layer** and **Self-Improving Reflector** for `tanjeetsarkar/vernier` (`omni-bi` v0.3), extending v0.2 (`M6–M10`) with zero breaking changes to v0.1/v0.2 databases or endpoints.

## 1. Architectural Guardrail: Data-Driven Self-Modification

Vernier MUST remain deterministic, auditable, and safe:
- **Never rewrite Python source code at runtime.** The harness engine (`engine.py`), SQL guardrails (`sql_guard.py`), and egress guards (`egress.py`) stay immutable.
- **All self-modification lives in versioned SQLite tables** (`project_memory`, `source_telemetry`, `playbooks`, `adaptations`) injected into prompts and routing in strict stability order, with full provenance and 1-click rollback.
- **Untrusted Data Isolation:** The Reflector learns **only** from deterministic tool outcomes (SQL errors/recoveries, HTTP status codes, latency) and explicit user signals (endorsements, HITL approvals/rejections, contradiction resolutions, logged decision outcomes)—**never** from raw scraped webpage text.

---

## 2. Feature A: First-Class Project Layer

### 2.1 Domain Models (`src/omni_bi/models.py`)

```python
from datetime import datetime
from typing import Any, Literal
from pydantic import BaseModel, Field

ProjectNameSource = Literal["default", "auto_derived", "user_renamed"]

class Project(BaseModel):
    id: str                                        # "prj_<uuid>" (or "prj_default")
    name: str = "Untitled Project"
    name_source: ProjectNameSource = "default"
    name_locked: bool = False                      # True once user manually renames
    goal_summary: str = ""                         # Auto-compacted 1-2 sentence working brief
    domain_tags: list[str] = Field(default_factory=list)
    include_global_knowledge: bool = False         # Opt-in cross-project recall
    status: Literal["active", "archived"] = "active"
    created_at: datetime
    updated_at: datetime
```

### 2.2 SQLite Schema & v0.2 Migration (`src/omni_bi/store/sqlite_projects.py`)

```sql
CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    name_source TEXT NOT NULL DEFAULT 'default',
    name_locked INTEGER NOT NULL DEFAULT 0,
    goal_summary TEXT NOT NULL DEFAULT '',
    domain_tags_json TEXT NOT NULL DEFAULT '[]',
    include_global_knowledge INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'active',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- Shared sources & entities linked by reference (prevents NotebookLM silo trap)
CREATE TABLE IF NOT EXISTS project_sources (
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    source_id TEXT NOT NULL,                       -- "doc_*" or "ds_*"
    source_kind TEXT NOT NULL,                     -- "document" | "dataset"
    linked_at TEXT NOT NULL,
    PRIMARY KEY (project_id, source_id)
);

CREATE TABLE IF NOT EXISTS project_entities (
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    entity_id TEXT NOT NULL,                       -- canonical_id
    linked_at TEXT NOT NULL,
    PRIMARY KEY (project_id, entity_id)
);
```

**Backward-Compatible Migration (`sqlite_base.py`):**
1. Ensure a default project `prj_default` (`name="Default Workspace"`, `name_source="default"`, `name_locked=0`) exists on startup.
2. Add `project_id TEXT NOT NULL DEFAULT 'prj_default'` via idempotent `ALTER TABLE` to `threads`, `runs`, `decisions`, and `semantic_entries` (where `project_id = 'global'` marks global cross-project semantic entries).
3. Backfill `project_sources` linking all pre-existing `documents` and `datasets` to `prj_default`.
4. Existing v0.1/v0.2 API calls that omit `project_id` transparently default to `prj_default`.

### 2.3 Auto-Derived Naming Lifecycle (`src/omni_bi/services.py`)

1. **Instant Create (`POST /v1/projects`):** Creates a project immediately with `name="Untitled Project"`, `name_locked=False` (zero blocking modal).
2. **Trigger 1 — First Ingest or First Run:** If `name_locked == False` and `name_source == "default"`:
   - Deterministic path (offline/mock/fallback): Derive 3–6 words from the ingested filename/page title/focal entity or first prompt (stripped of stopwords, title-cased).
   - LLM path (if reachable, 5 s timeout): Generate a crisp 3–6 word title + 1-sentence `goal_summary` + up to 3 `domain_tags`.
   - Persist with `name_source="auto_derived"`, emitting an `AdaptationRecord(kind="project_rename")` so the rename is visible and undoable.
3. **Trigger 2 — One-Time Scope Refinement:** After the 3rd completed run in a project, if `name_locked == False` and `name_source == "auto_derived"`, optionally refine `name` and `goal_summary` once (recording `refinement_done` in metadata so it never churns).
4. **Manual Rename (`PATCH /v1/projects/{id}`):** Updating `name` sets `name_source="user_renamed"` and `name_locked=True`. Auto-naming MUST check `if project.name_locked: return` before any update.

### 2.4 Project API Routes (`src/omni_bi/api/routes/projects.py`)

| Method & Path | Behavior |
| :--- | :--- |
| `GET /v1/projects` | List projects (`status=active|archived`), ordered by `updated_at DESC`, with source/run/decision counts |
| `POST /v1/projects` | Create new project immediately (optional `name`; if provided, sets `name_locked=True`) |
| `PATCH /v1/projects/{id}` | Rename (`name_locked=True`), update `goal_summary`, toggle `include_global_knowledge`, or archive |
| `POST /v1/projects/{id}/sources` | Link an existing workspace `doc_*` or `ds_*` into this project without re-ingesting |
| `DELETE /v1/projects/{id}/sources/{source_id}` | Unlink source from project (does not delete underlying shared blob/table) |

---

## 3. Feature B: Self-Improving Reflector & Adaptation Engine

### 3.1 Domain Models (`src/omni_bi/models.py`)

```python
MemoryKind = Literal["sql_pattern", "judgment_rule", "calibration_lesson"]
AdaptationStatus = Literal["active", "pending_approval", "rolled_back", "disabled"]

class ProjectMemoryEntry(BaseModel):
    id: str                                        # "mem_<uuid>"
    project_id: str                                # "prj_*" or "global"
    kind: MemoryKind
    title: str
    rule_text: str                                 # Concrete instruction or SQL fix pattern
    trigger_keywords: list[str] = Field(default_factory=list)
    evidence_run_ids: list[str] = Field(default_factory=list)
    origin: Literal["auto_learned", "user_approved", "user_authored"]
    status: AdaptationStatus = "active"
    hit_count: int = 0
    created_at: datetime
    updated_at: datetime

class SourceTelemetry(BaseModel):
    source_key: str                                # e.g. "plugin:sec_edgar" or "domain:cms.gov"
    entity_type: str                               # e.g. "Organization", "Facility", "*"
    total_calls: int = 0
    success_calls: int = 0
    blocked_calls: int = 0                         # 401/402/403/429/paywall
    cited_in_decisions: int = 0                    # Yield metric: how often used in final decisions
    avg_latency_ms: float = 0.0
    reliability_score: float = 0.5                 # Recomputed [0.0, 1.0]
    updated_at: datetime

class PlaybookStep(BaseModel):
    step_index: int
    plugin_name: str                               # Tool or Transform name
    purpose: str
    param_template: dict[str, Any] = Field(default_factory=dict)

class Playbook(BaseModel):
    id: str                                        # "plb_<uuid>"
    project_id: str                                # "prj_*" or "global"
    name: str
    description: str
    trigger_pattern: str                           # When to suggest/apply this playbook
    steps: list[PlaybookStep]
    source_run_id: str | None = None
    status: Literal["draft", "active", "disabled"] = "draft"
    times_used: int = 0
    created_at: datetime

class AdaptationRecord(BaseModel):
    id: str                                        # "adp_<uuid>"
    project_id: str
    scope: Literal["project", "global"] = "project"
    kind: Literal[
        "project_rename", "sql_pattern", "source_weight",
        "judgment_rule", "playbook_draft", "working_brief"
    ]
    summary: str                                   # Human-readable explanation of what changed & why
    target_id: str                                 # ID of modified memory/playbook/project/telemetry
    before_json: dict[str, Any] = Field(default_factory=dict)
    after_json: dict[str, Any] = Field(default_factory=dict)
    evidence_run_ids: list[str] = Field(default_factory=list)
    status: AdaptationStatus = "active"
    created_at: datetime
```

Extend `Decision` (`src/omni_bi/models.py`) with optional outcome calibration fields:
- `review_at: datetime | None = None`
- `outcome_status: Literal["pending", "confirmed", "partial", "wrong"] = "pending"`
- `actual_outcome: str | None = None`
- `lessons_learned: str | None = None`

### 3.2 SQLite Tables (`src/omni_bi/store/sqlite_learning.py`)

```sql
CREATE TABLE IF NOT EXISTS project_memory (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    title TEXT NOT NULL,
    rule_text TEXT NOT NULL,
    trigger_keywords_json TEXT NOT NULL DEFAULT '[]',
    evidence_run_ids_json TEXT NOT NULL DEFAULT '[]',
    origin TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    hit_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE VIRTUAL TABLE IF NOT EXISTS project_memory_fts USING fts5(
    memory_id UNINDEXED,
    project_id UNINDEXED,
    title,
    rule_text,
    tokenize='porter unicode61'
);

CREATE TABLE IF NOT EXISTS source_telemetry (
    source_key TEXT NOT NULL,
    entity_type TEXT NOT NULL,
    total_calls INTEGER NOT NULL DEFAULT 0,
    success_calls INTEGER NOT NULL DEFAULT 0,
    blocked_calls INTEGER NOT NULL DEFAULT 0,
    cited_in_decisions INTEGER NOT NULL DEFAULT 0,
    avg_latency_ms REAL NOT NULL DEFAULT 0.0,
    reliability_score REAL NOT NULL DEFAULT 0.5,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (source_key, entity_type)
);

CREATE TABLE IF NOT EXISTS playbooks (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    name TEXT NOT NULL,
    description TEXT NOT NULL,
    trigger_pattern TEXT NOT NULL,
    steps_json TEXT NOT NULL,
    source_run_id TEXT,
    status TEXT NOT NULL DEFAULT 'draft',
    times_used INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS adaptations (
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
);
```

### 3.3 The 5 Self-Improvement Loops (`src/omni_bi/harness/reflector.py`)

Run `Reflector.on_run_finished(run_id)` asynchronously via `asyncio.create_task` after `run_completed`, `approval_resolved` (on rejection), `run_endorsed`, or `decision_outcome_recorded`:

1. **SQL Error-Recovery Loop (Auto-Apply):** Scan `run_events` for any failed `duckdb_sql` tool call followed by a succeeding `duckdb_sql` call in the same run. Extract `(failed_error, fixed_sql_pattern)` into `project_memory(kind="sql_pattern", status="active")` and log an `AdaptationRecord`.
2. **Source Reliability Scoring Loop (Auto-Apply):** Update `source_telemetry` after every `web_fetch`, `web_search`, or `Transform` call and when a `Decision` cites a source. Recompute:
   `reliability_score = 0.45 * success_rate + 0.35 * (1 - blocked_rate) + 0.20 * min(1.0, cited_in_decisions / max(1, total_calls))`
   `harness/routing.py` sorts candidate transforms and search providers by `reliability_score DESC` (excluding sources whose `blocked_rate > 0.8` over `>= 5` calls unless explicitly forced).
3. **Judgment & Calibration Loop (HITL-Proposed):**
   - When a user **rejects** an `ApprovalCard` with a `note` (e.g., *"Always verify against official registry before exporting"*), or records a `Decision` outcome as `partial`/`wrong` with `lessons_learned`, distill a candidate `ProjectMemoryEntry(kind="judgment_rule", status="pending_approval")` and log an `AdaptationRecord(status="pending_approval")`.
   - User approves with 1 click in the **System Learning** drawer (optionally promoting to `scope="global"`).
4. **Playbook Synthesis Loop (Auto-Draft, User-Promoted):**
   - When a run with `>= 3` tool/transform steps is **endorsed** (`POST /v1/runs/{id}/endorse`), synthesize its ordered tool sequence into a `Playbook(status="draft")` and log an `AdaptationRecord`. Users activate or run it in 1 click from the project home screen.
5. **Working Brief Compaction (Auto-Apply):** Every 5 completed runs in a project, refresh `projects.goal_summary` (capped at 400 chars) from verified decisions and endorsed runs so long-lived projects remain sharp without bloating token budgets.

### 3.4 Prompt Injection & Rollback Rules
- **Stability-Ordered Injection (`harness/prompts.py`):**
  1. Static System Rules
  2. Global Approved Judgment Rules + Endorsed Semantic Glossary (`<= 4 KB`)
  3. Project Working Brief + Active Project Memory Rules (top-8 by FTS5 match + `hit_count`, `<= 2 KB`)
  4. Active Project Dataset Profiles
  5. Thread History → Current User Prompt
- **API Routes (`src/omni_bi/api/routes/learning.py`):**
  - `GET /v1/projects/{id}/adaptations` (list versioned self-modifications, filterable by `status`)
  - `POST /v1/adaptations/{id}/approve` (activates a `pending_approval` rule; optional `promote_global=true`)
  - `POST /v1/adaptations/{id}/rollback` (restores `before_json`, marks `rolled_back` / disables memory or playbook)
  - `GET /v1/projects/{id}/playbooks` & `POST /v1/playbooks/{id}/run`
  - `POST /v1/decisions/{id}/outcome` (records `outcome_status`, `actual_outcome`, `lessons_learned` and triggers calibration reflector)
- **Frontend (`WorkspaceBar.tsx` + `LearningDrawer.tsx`):**
  - Top bar shows the active **Project Switcher** (inline click-to-rename + **New Project** button).
  - **"Learning"** badge in `WorkspaceBar` opens `LearningDrawer.tsx` showing pending self-modification proposals (1-tap Approve / Promote to Global / Dismiss), active learned rules, source reliability scores, playbooks, and 1-click **Rollback** on every adaptation.

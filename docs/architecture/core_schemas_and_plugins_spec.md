# CORE_SCHEMAS_AND_PLUGINS_SPEC.md — Concrete Data, Plugin & Harness Specifications

This specification is the implementation contract for coding agents. All field names, types, SQL schemas, plugin protocols, and SSE event payloads below are authoritative for v1.

## 1. Canonical Domain Models (`src/omni_bi/models.py`)

All models use **Pydantic v2** (`BaseModel`, `ConfigDict(extra="forbid")` on request/config models). IDs are ULID or UUIDv4 strings prefixed by entity type (e.g., `doc_`, `ds_`, `thr_`, `run_`, `viz_`, `dec_`, `apr_`).

```python
from datetime import datetime
from typing import Any, Literal
from pydantic import BaseModel, Field

# --- Stage 1 & 2: Data & Knowledge ---

class Document(BaseModel):
    id: str                           # "doc_<uuid>"
    source_plugin: str                # e.g., "rss_news", "web_url"
    source_uri: str                   # Canonical URL or file path
    title: str
    content_md: str                   # Normalized Markdown body
    content_hash: str                 # SHA-256 hex of normalized content
    published_at: datetime | None = None
    ingested_at: datetime
    metadata: dict[str, Any] = Field(default_factory=dict)

class ColumnProfile(BaseModel):
    name: str
    dtype: str                        # DuckDB type string
    null_pct: float
    distinct_count: int
    sample_values: list[Any] = Field(default_factory=list)

class Dataset(BaseModel):
    id: str                           # "ds_<uuid>"
    name: str                         # SQL-safe table name in DuckDB
    source_plugin: str                # e.g., "local_dataset"
    source_uri: str                   # Original filename or URL
    blob_hash: str                    # SHA-256 of raw file in data/blobs/
    row_count: int
    columns: list[ColumnProfile]
    ingested_at: datetime
    metadata: dict[str, Any] = Field(default_factory=dict)

class Entity(BaseModel):
    id: str                           # "ent_<uuid>"
    name: str
    entity_type: str                  # e.g., "organization", "person", "product", "metric"
    aliases: list[str] = Field(default_factory=list)
    source_doc_ids: list[str] = Field(default_factory=list)

class Edge(BaseModel):
    id: str                           # "edg_<uuid>"
    source_entity_id: str
    target_entity_id: str
    relation: str                     # e.g., "SUPPLIES_TO", "ACQUIRED", "IMPACTS"
    evidence_doc_id: str
    confidence: float = Field(ge=0.0, le=1.0, default=0.8)

# --- Stage 3: Simplified Harness ---

RunStatus = Literal[
    "queued", "running", "awaiting_approval", "completed", "failed", "cancelled"
]

class Thread(BaseModel):
    id: str                           # "thr_<uuid>"
    title: str
    created_at: datetime
    updated_at: datetime

class Run(BaseModel):
    id: str                           # "run_<uuid>"
    thread_id: str
    prompt: str
    status: RunStatus = "queued"
    steps_used: int = 0
    tokens_used: int = 0
    tool_calls_used: int = 0
    active_ms: int = 0
    final_answer: str | None = None
    error: str | None = None
    created_at: datetime
    updated_at: datetime

class RunEvent(BaseModel):
    seq: int                          # Monotonic per-run integer (SSE id)
    run_id: str
    event_type: Literal[
        "run_started", "thinking", "tool_call", "tool_result",
        "view_spec", "approval_required", "approval_resolved",
        "decision_created", "token_delta", "run_completed", "run_failed", "run_cancelled"
    ]
    payload: dict[str, Any]
    created_at: datetime

# --- Stage 4: Declarative Visualizations ---

class ViewSpec(BaseModel):
    id: str                           # "viz_<uuid>"
    run_id: str
    kind: Literal["chart", "table", "graph", "brief"]
    title: str
    spec: dict[str, Any]              # ECharts option | {columns, rows} | {nodes, edges} | {markdown, citations}
    source_ids: list[str] = Field(default_factory=list)
    created_at: datetime

# --- Stage 5: Decisions & HITL Approvals ---

class DecisionOption(BaseModel):
    label: str
    pros: list[str]
    cons: list[str]
    estimated_impact: str | None = None

class Decision(BaseModel):
    id: str                           # "dec_<uuid>"
    run_id: str
    title: str
    recommendation: str
    rationale: str
    confidence: Literal["low", "medium", "high"]
    assumptions: list[str] = Field(default_factory=list)
    options: list[DecisionOption] = Field(default_factory=list)
    evidence_ids: list[str] = Field(default_factory=list)  # doc_*, ds_*, viz_* IDs
    created_at: datetime

class ApprovalRequest(BaseModel):
    id: str                           # "apr_<uuid>"
    run_id: str
    action_plugin: str
    action_args: dict[str, Any]
    args_digest: str                  # SHA-256 of canonical JSON action_args
    reason: str
    status: Literal["pending", "approved", "rejected"] = "pending"
    decided_at: datetime | None = None
    created_at: datetime
```

## 2. SQLite Schema (`src/omni_bi/store/sqlite_store.py`)

Initialize `data/omni.db` with `PRAGMA journal_mode=WAL; PRAGMA foreign_keys=ON;`.

```sql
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
    doc_id UNINDEXED,
    title,
    content_md,
    tokenize='porter unicode61'
);

-- Vector table via sqlite-vec extension (dimension configured via EMBEDDING_DIM, default 768)
CREATE VIRTUAL TABLE IF NOT EXISTS document_chunks_vec USING vec0(
    chunk_id TEXT PRIMARY KEY,
    doc_id TEXT,
    chunk_text TEXT,
    embedding FLOAT[768]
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
    metadata_json TEXT NOT NULL DEFAULT '{}'
);

-- Note: Legacy v0.1 global graph tables (`entities`, `edges`) were DROPPED in migration `0012_drop_legacy_v01_entities`
-- (`SCHEMA_VERSION = 14`). Superseded by `ontology_nodes`/`ontology_edges` (Living Brief) and
-- `canonical_entities`/`entity_links` (manual Investigation Canvas).
CREATE TABLE IF NOT EXISTS entities (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    entity_type TEXT NOT NULL,
    aliases_json TEXT NOT NULL DEFAULT '[]',
    source_doc_ids_json TEXT NOT NULL DEFAULT '[]'
);

CREATE TABLE IF NOT EXISTS edges (
    id TEXT PRIMARY KEY,
    source_entity_id TEXT NOT NULL REFERENCES entities(id),
    target_entity_id TEXT NOT NULL REFERENCES entities(id),
    relation TEXT NOT NULL,
    evidence_doc_id TEXT NOT NULL REFERENCES documents(id),
    confidence REAL NOT NULL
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
    messages_json TEXT NOT NULL DEFAULT '[]', -- Persisted LLM message state for HITL resume
    steps_used INTEGER NOT NULL DEFAULT 0,
    tokens_used INTEGER NOT NULL DEFAULT 0,
    tool_calls_used INTEGER NOT NULL DEFAULT 0,
    active_ms INTEGER NOT NULL DEFAULT 0,
    final_answer TEXT,
    error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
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
    created_at TEXT NOT NULL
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
    decided_at TEXT,
    created_at TEXT NOT NULL
);
```

## 3. DuckDB Analytics Contract (`src/omni_bi/store/duckdb_store.py`)

- **Database file:** `data/analytics.duckdb`.
- **Table registration:** On CSV/Parquet/JSON ingest, sanitize table name to `^[a-z][a-z0-9_]{0,62}$`, load via `CREATE OR REPLACE TABLE "<name>" AS SELECT * FROM read_csv_auto(...)` (or `read_parquet` / `read_json_auto`).
- **Automatic profiling:** Immediately run `SUMMARIZE "<name>"` plus `SELECT * FROM "<name>" LIMIT 3` to build `list[ColumnProfile]`.
- **Safe read-only execution (`execute_readonly_sql`):**
  1. Reject multi-statement queries (disallow `;` outside string literals) and reject non-read keywords (`INSERT`, `UPDATE`, `DELETE`, `DROP`, `ALTER`, `CREATE`, `COPY`, `ATTACH`, `DETACH`, `INSTALL`, `LOAD`, `PRAGMA`, `CALL`).
  2. Open a read-only cursor (`duckdb.connect(path, read_only=True)`).
  3. Wrap query with `LIMIT 500` if no explicit limit is present.
  4. Return `{"columns": [...], "rows": [...], "row_count": N, "truncated": bool}`.

## 4. The 4 Plugin Protocols (`src/omni_bi/plugins/protocols.py`)

Every plugin exposes a unique `name`, `description`, and Pydantic `InputSchema` so the registry can auto-generate JSON Schema for both the API and LLM function calling.

```python
from typing import Any, Protocol
from pydantic import BaseModel
from omni_bi.models import Document, Dataset, ViewSpec

class PluginContext(BaseModel):
    model_config = {"arbitrary_types_allowed": True}
    run_id: str | None = None
    store: Any          # MetadataStore
    analytics: Any      # AnalyticsStore
    llm: Any            # LLMClient

class IngestResult(BaseModel):
    documents: list[Document] = []
    datasets: list[Dataset] = []
    skipped_duplicates: int = 0

class Ingestor(Protocol):
    name: str
    description: str
    InputSchema: type[BaseModel]
    async def ingest(self, ctx: PluginContext, params: BaseModel) -> IngestResult: ...

class ToolResult(BaseModel):
    ok: bool
    data: Any
    citations: list[str] = []           # doc_*, ds_* IDs referenced
    view_spec: ViewSpec | None = None   # Optional visual emitted directly by tool
    error: str | None = None

class Tool(Protocol):
    name: str
    description: str
    InputSchema: type[BaseModel]
    requires_approval: bool             # False for read-only research tools
    async def execute(self, ctx: PluginContext, params: BaseModel) -> ToolResult: ...

class Visualizer(Protocol):
    name: str
    kind: str                           # "chart" | "table" | "graph" | "brief"
    InputSchema: type[BaseModel]
    def build_spec(self, run_id: str, params: BaseModel) -> ViewSpec: ...

class Action(Protocol):
    name: str
    description: str
    InputSchema: type[BaseModel]
    requires_approval: bool             # MUST default to True
    async def execute(self, ctx: PluginContext, params: BaseModel) -> ToolResult: ...
```

### Starter Built-In Plugins (v1)

| Category | Plugin Name | Behavior |
| :--- | :--- | :--- |
| **Ingestor** | `web_url` | Fetches URL via `httpx` (blocking private/loopback IPs), extracts main article Markdown (`trafilatura` or `beautifulsoup4` + `html2text`), hashes, returns `Document`. |
| **Ingestor** | `rss_news` | Parses RSS/Atom feed (`feedparser`), fetches/normalizes entries, deduplicates by `content_hash`, returns `list[Document]`. |
| **Ingestor** | `local_dataset` | Accepts CSV, Parquet, or JSON upload, saves raw file to `data/blobs/`, registers & profiles table in DuckDB, returns `Dataset`. |
| **Tool** | `list_sources` | Lists available DuckDB datasets (with column profiles) and recent documents so the LLM knows what data exists. |
| **Tool** | `duckdb_sql` | Runs read-only analytical SQL on DuckDB and returns tabular rows + dataset ID citation. |
| **Tool** | `doc_search` | Hybrid search (SQLite FTS5 + `sqlite-vec` cosine similarity, fused via RRF) returning top-k snippets with `doc_*` IDs. |
| **Tool** | `web_fetch` | Live on-demand web fetch for filling knowledge gaps; optionally ingests fetched page as a `Document` for provenance. |
| **Tool** | `create_view` | Invokes a `Visualizer` (`chart`, `table`, `graph`, `brief`) to emit and persist a `ViewSpec`. |
| **Tool** | `record_decision` | Persists a structured `Decision` linked to cited `doc_*`, `ds_*`, and `viz_*` IDs. |
| **Action** | `export_report` | Writes a self-contained Markdown, HTML, PDF, or DOCX decision brief (+ optional Fact-Check Appendix) to `data/exports/` (`requires_approval=True`). |
| **Action** | `webhook` | Sends a JSON payload with decision summary to a configured URL (`requires_approval=True`). |

## 5. Harness State Machine & SSE Contract (`src/omni_bi/harness/engine.py`)

### Execution Loop
1. Create `Run` (`status="running"`), emit `run_started`.
2. Build system prompt containing: BI researcher instructions, active dataset names/schemas summary, and OpenAI function schemas for all enabled `Tool` and `Action` plugins.
3. Loop until the model returns a final answer, an approval is required, the user cancels, or `DEFAULT_TIMEOUT_SECONDS` (active time) expires:
   - Check cooperative cancellation flag; if cancelled, set `status="cancelled"`, emit `run_cancelled`, return.
   - Call `LLMClient.chat(messages, tools)`. Increment `steps_used` and `tokens_used` (read-only telemetry).
   - If the LLM returns a final text response with no tool calls: persist `final_answer`, set `status="completed"`, emit `run_completed`, return.
   - For each requested tool call:
     - Increment `tool_calls_used`, look up plugin in `PluginRegistry`, and validate arguments against `InputSchema`.
     - **HITL Check:** If `plugin.requires_approval` is `True`:
       - Compute `args_digest = sha256(canonical_json(args))`.
       - Persist `ApprovalRequest(status="pending")` and current `messages_json` in `runs`.
       - Set `status="awaiting_approval"`, emit `approval_required`, and exit the loop cleanly.
     - Otherwise emit `tool_call`, execute `plugin.execute(ctx, validated_args)`, persist any returned `ViewSpec` (emitting `view_spec`), append tool result to `messages`, emit `tool_result`.
4. If active time exceeds `DEFAULT_TIMEOUT_SECONDS`, mark `failed` with `"timeout: exceeded active time limit (<N>s)"`.

### HITL Resume Flow
When `POST /v1/approvals/{approval_id}/decide` receives `{"decision": "approved" | "rejected", "note": "..."}`:
1. Verify `approval.status == "pending"` and verify `args_digest` matches stored args.
2. Update approval status and emit `approval_resolved`.
3. If `approved`, execute the `Action` plugin and append its `ToolResult` to the run's persisted `messages_json`; if `rejected`, append a tool message `"Action rejected by user: <note>"`.
4. Set `run.status = "running"` and resume the harness loop from step 3.

### SSE Wire Format (`GET /v1/runs/{run_id}/stream`)
- Supports HTTP header `Last-Event-ID: <seq>`. On connect, immediately query SQLite for all `run_events` with `seq > last_seq` and stream them before attaching to the live `EventBus`.
- Format per event:
  ```text
  id: 4
  event: view_spec
  data: {"seq":4,"run_id":"run_01...","event_type":"view_spec","payload":{...},"created_at":"..."}

  ```
- Close the stream cleanly after emitting `run_completed`, `run_failed`, `run_cancelled`, or `approval_required`.

## 6. As-Built v1 Additions & Deviations

The sections above are the original contract. The code extends it in the ways listed here, and `src/omni_bi/models.py` is authoritative for exact field lists. `uv run omni-bi schema` exports the generated OpenAPI document. `tests/unit/test_docs.py` fails if any `EventType` or `/v1` route is missing from this document.

### 6.1 Transparency events (live activity timeline)
Every unit of work runs as a **step**. The UI renders steps as a timeline in real time, and replay works through `Last-Event-ID` or `?after=<seq>`.

| Event | Payload | Meaning |
| :--- | :--- | :--- |
| `run_started` | `{thread_id, model, web_search}` | Run accepted; shows the active model and whether public web search is effective. |
| `step_started` | `{step_id, kind, label}` | `kind` ∈ `routing`, `probe`, `llm`, `tool`, `action`, `synthesis`; `label` is a plain-English "doing now" line. |
| `step_completed` | `{step_id, status, summary, details, duration_ms}` | `status` ∈ `ok`, `error`, `skipped`, `cancelled`; `details` is a redacted, expandable `ActivityDetail`. |
| `sources_planned` | `{step_id, intents, candidates}` | Routing result: the detected intents plus every `SourceCandidate` (`kind` ∈ `dataset`, `documents`, `document`, `web`, `mcp`), each with `selected`, `score`, and a human-readable `reason`. Skipped sources say why, e.g. "Skipped: web search is not enabled for this workspace". |
| `tool_call` / `tool_result` | `{step_id, tool, label, details}` / `{step_id, tool, ok, summary, details, citations}` | Tool I/O tied to its step. |
| `data_organized` | `{coverage, source_count, doc_ids, sources, blocked_count, extracted_table}` | Stage 2 auto-acquire and organize finished for a `MISSING`/`PARTIAL` query (when public web search is opted in). `extracted_table` describes `web_extracted_<run_id>` when structured rows were promoted to Silver Parquet. |
| `research_plan_ready` | `{pack_id, subject, facets}` | v1.1 multi-facet research plan created before web acquisition begins (`facets` lists `{facet_id, label, search_query, status}`). |
| `facet_completed` | `{facet_id, sources_added, status}` | v1.1 single research facet finished (`status` ∈ `completed`, `skipped`, `blocked`, `failed`). |
| `ontology_updated` | `{nodes_added, edges_added, total_nodes}` | v1.1 domain ontology graph updated with newly extracted/resolved entities and edges. |
| `report_patched` | `{version, changed_block_ids}` | v1.1 `LivingReport` incrementally patched to `version` without overwriting untouched blocks. |
| `thinking` | `{text}` | Short model narration between tool calls. |
| `view_spec` | the full `ViewSpec` | A visual is ready (emitted by `create_view`). |
| `view_created` | `{view_id, kind, title, source_ids, synthesized}` | Stage 4 mandatory visual guarantee: emitted for every view before `run_completed` (`synthesized: true` for deterministic fallback views; metadata only, no raw rows or prompt text). |
| `decision_created` | `{decision_id, title, confidence, evidence_ids}` | A decision was recorded. |
| `approval_required` / `approval_resolved` | `{approval_id, action, reason, label, details}` / `{approval_id, action, decision, note}` | HITL gate. |
| `run_resumed` | `{approval_id, message}` | Emitted when a paused run continues after a decision. |
| `token_delta` | `{text}` | Reserved for token streaming. |
| `run_completed` / `run_failed` / `run_cancelled` | `{final_answer, citations, unverified_ids, provenance, view_spec_ids, provenance_summary}` / `{error}` / `{reason}` | Terminal events. `unverified_ids` lists any IDs cited in the answer that were never returned by a tool in this run. `provenance` is the answer's `ExecutionProvenance` (§7.3). `view_spec_ids` lists all guaranteed `ViewSpec` IDs, and `provenance_summary` summarizes row counts, source count, and uncertainty flags. |

Every event also carries `seq` (gapless and monotonic per run), and the SSE `id:` equals `seq`.

### 6.2 Source routing ("where to look")
Before the first model call, `harness/routing.py` builds a source plan:
1. `harness/intents.py` detects intents (`quantitative`, `explanatory`, `external`, `decision`) and key terms.
2. `harness/probes.py` checks each source:
   - **datasets:** table, column, and sample-value overlap, plus a value probe that counts matching rows;
   - **documents:** hybrid FTS5 and vector search, where semantic-only hits count only below `ROUTE_SEMANTIC_MAX_DISTANCE`;
   - **web:** policy-gated;
   - **MCP:** registered `mcp_*` tools.
3. The plan is emitted as `sources_planned`, and also passed to the model as a ranked, reasoned hint in the system prompt. The model may still call any enabled tool.

Public web search is used only when a provider is configured (`WEB_SEARCH_PROVIDER=searxng`) **and** the workspace has opted in (`PUT /v1/workspace/settings {"web_search_enabled": true}`). Queries are minimized before they are sent (`net/search.py::minimize_query`): dataset names, column names, `snake_case` identifiers, URLs, emails, IP addresses, long numbers, and secret-like tokens are removed.

### 6.3 Model, table, and setting additions
- **Models:**
  - `Run` records `steps_used`, `tool_calls_used`, `tokens_used`, `active_ms`, `final_answer`, and `error` (read-only telemetry; `RunBudget` and `runs.budget_json` were removed in schema v8 / Alembic `0006_drop_run_budget`).
  - `ApprovalRequest` adds `tool_call_id` and `execution_status` (`not_started`, `running`, `succeeded`, `failed`, `uncertain`) so a crash mid-action is never silently retried.
  - `SearchHit` adds `distance` and `match`.
  - Public payload models: `ActivityDetail`, `StepStartedPayload`, `StepCompletedPayload`, `SourceCandidate`, `SourcesPlannedPayload`, `ToolCallPayload`, `ToolResultPayload`, `WorkspaceSettings`, `WorkspaceStatus`.
  - `PluginContext` is a dataclass.
  - `ToolResult` (in `protocols.py`) carries `ok`, `data`, `citations`, `view_spec`, `decision`, `leads`, `summary`, `details`, `skipped`, and `error`.
- **ID prefixes:** adds `stp_` (step) and `apr_` (approval).
- **SQLite tables:** adds `meta` (schema version) and `workspace_settings`.
- **Store modules:** `sqlite_store.py` is composed from `sqlite_base.py`, `sqlite_knowledge.py`, `sqlite_runs.py`, and `sqlite_approvals.py`. `sql_guard.py` holds the DuckDB read-only validator.
- **Harness modules:** `engine.py` is split into `runner.py` (run lifecycle), `dispatch.py` (tool dispatch and HITL), `prompts.py`, `routing.py`, `intents.py`, and `probes.py`.
- **Settings:** adds `LLM_PROVIDER` (`openai` | `openrouter` | `mock`), `EMBEDDING_BASE_URL`, `EMBEDDING_API_KEY`, `OMNI_MOCK_SCRIPT`, `OMNI_MOCK_DELAY_MS`, `ROUTE_SEMANTIC_MAX_DISTANCE`, `WEB_SEARCH_PROVIDER`/`WEB_SEARCH_URL`/`WEB_SEARCH_MAX_RESULTS`, `UPLOAD_MAX_BYTES`, `OMNI_PLUGIN_DIRS`, `MCP_ENABLED`, and `MCP_SERVERS_JSON`. All are listed in `.env.example`.
- **OpenRouter:** `LLM_PROVIDER=openrouter` uses `https://openrouter.ai/api/v1` for chat (and embeddings unless `EMBEDDING_BASE_URL` overrides the embedding endpoint), requires `LLM_API_KEY`, sends `encoding_format="float"`, and checks embedding vector lengths against `EMBEDDING_DIM`. `EMBEDDING_API_KEY` overrides the embedding key; `LLM_API_KEY` is never sent to a different origin. `LLM_BASE_URL` remains configurable in `openai` mode.

### 6.4 Plugin additions
- `web_search` (Tool): uses SearXNG and is unavailable unless configured and opted in. Results are leads only; the model must `web_fetch` a page before citing it.
- `extract_entities`: deferred/superseded by `omni_bi.ontology.extractor` (`ontology_nodes` / `ontology_edges`). Legacy v0.1 `entities` and `edges` tables were dropped in migration `0012_drop_legacy_v01_entities` (`SCHEMA_VERSION = 14`).
- **MCP bridge** (`plugins/mcp_adapter.py`): disabled by default (`MCP_ENABLED=false`).
  - Uses Streamable HTTP JSON-RPC.
  - Each allowlisted remote tool becomes a native `Tool` named `mcp_<server>_<tool>`.
  - Tools annotated `readOnlyHint=false` or `destructiveHint=true` are refused.
  - Output is capped at `max_output_chars`.
  - Unreachable servers are skipped with a log line.

### 6.5 Endpoint additions
| Method & Path | Purpose |
| :--- | :--- |
| `POST /v1/ingest/upload` | Multipart file upload. `.xml`/`.rss`/`.atom` go to `rss_news`; everything else goes to `local_dataset`. Size is capped by `UPLOAD_MAX_BYTES`. |
| `GET /v1/documents/{id}` | One document with provenance. |
| `GET /v1/datasets/{id}` | One dataset with its column profile. |
| `GET /v1/threads`, `GET /v1/threads/{id}`, `GET /v1/threads/{id}/runs` | Thread browsing. |
| `GET /v1/runs/{id}` | Run status and usage telemetry. |
| `GET /v1/runs/{id}/events?after=<seq>` | Non-streaming event replay. |
| `GET /v1/runs/{id}/views`, `GET /v1/runs/{id}/approvals` | Artifacts of a run. |
| `GET /v1/approvals` | Pending and resolved approvals. |
| `GET /v1/decisions/{id}` | One decision with its evidence and views. |
| `GET /v1/views/{id}` | One persisted `ViewSpec`. |
| `GET /v1/workspace`, `PUT /v1/workspace/settings` | Model and web-search status; web-search opt-in. |
| `POST /v1/pipelines/{source_id}/sync` | Enqueues an async `pipeline_sync` job on `SQLiteJobQueue` and returns `202` (`pipeline_run_id`, `job_id`, `status`). |
| `GET /v1/pipelines/runs` | Lists Medallion `PipelineRun` records filtered by optional `project_id` and `source_id`. |
| `GET /v1/pipelines/runs/{run_id}` | Fetches one `PipelineRun` with quality checks and snapshot metadata. |
| `GET /v1/pipelines/dlq` | Lists quarantined `DlqRecord` items filtered by optional `source_id`, `pipeline_run_id`, and `replayed`. |
| `POST /v1/pipelines/dlq/{dlq_id}/replay` | Enqueues an async `dlq_replay` job on `SQLiteJobQueue` and returns `202` (`404` unknown, `409` already replayed). |
| `GET /v1/projects/{project_id}/report` | Returns the latest `LivingReport` for the project (optional `?version=` snapshot; `404` if none exists). |
| `GET /v1/projects/{project_id}/report/versions` | Lists version summaries (`version`, `changed_block_ids`, `patch_summary`, `run_id`, `created_at`) for the project's report (`[]` if none). |
| `GET /v1/projects/{project_id}/report/blocks/{block_id}/provenance` | Returns persistent block-level claim provenance (`sql_queries`, Silver Parquet `snapshots` with 5-row previews, `documents` with fetch timestamps/hashes/page hints/quotes, `rich_viz_backing`, `passages`, and `version_runs`). |
| `POST /v1/projects/{project_id}/report/export` | Exports the latest (or specified `version`) `LivingReport` as downloadable PDF, DOCX, Markdown, or XSS-escaped HTML with inline SVG/2× PNG charts and optional Fact-Check Appendix (`{"format": "pdf" \| "docx" \| "markdown" \| "html", "version": int \| null, "include_fact_check_appendix": true}`). |
| `GET /v1/projects/{project_id}/ontology` | Returns the ranked typed ontology subgraph (`limit=25`, `types`, `focal_node_id`, `include_cross_project`) plus `total_nodes`, `showing_count`, and `cross_project_links`. |
| `POST /v1/projects/{project_id}/ontology/{node_id}/expand` | Enqueues a targeted follow-up research run (`202`) expanding the selected ontology entity (optional `thread_id` in body). |
| `GET /v1/extensions` | Lists Research Packs, Data Connectors, MCP servers, and Actions with plain-English status and approval flags. |
| `PUT /v1/extensions/packs/{pack_id}` | Toggles `enabled` or updates a custom `ResearchPack` (`404` if unknown). |
| `POST /v1/extensions/packs` | Creates a custom `ResearchPack` (`201`; `409` on duplicate ID). |
| `POST /v1/extensions/mcp/test` | Tests an `http`/`https` MCP server URL (`<= 10s`, `follow_redirects=False`) and lists discovered tools with read-only flags (`access.yaml`-gated; Admin-only by default). |
| `GET /v1/admin/audit` | Lists append-only security and governance audit events (Admin only; supports `action`, `actor_id`, `project_id`, `since`, `limit`, and `?format=json\|jsonl\|csv`). |
| `GET /v1/admin/usage` | Aggregates monthly LLM tokens, USD cost estimates, run latency, and DLQ rate by project/user/model (Admin only). |
| `GET /v1/projects/{project_id}/usage` | Returns read-only monthly token budget status for the active project (`BudgetStatus`). |
| `GET /healthz` | Liveness and version (no auth, `api/routes/health.py`). |
| `GET /readyz` | Readiness check: database ping, optional worker heartbeat, and optional LLM `/models` probe (no auth, `200` or `503`). |

`GET /v1/runs/{id}/stream` also accepts `?after=<seq>`, which is equivalent to `Last-Event-ID`. The web client uses `fetch` streaming rather than `EventSource` so that it can send `X-API-Key`.

## 7. v0.2 Additions (M6–M10)

The v0.2 specification is [v0_2_spec_overview_and_ux.md](../archive/v0_2_spec_overview_and_ux.md). This section records what was built and any deviations from it.

### 7.1 Semantic layer & stability-ordered prompts (M6)
- **Models:**
  - `SemanticEntry` (`id` prefix `sem_`; `kind`: `metric` | `glossary` | `endorsed_query`; `name`, `description`, `dataset_name`, `sql_expression`, `synonyms`, `endorsed`, `source_run_id`, timestamps).
  - Request bodies: `SemanticEntryCreate`, `SemanticEntryPatch` (all fields optional) and `EndorseRunRequest` (optional `name`, `description`).
- **SQLite table** (in `sqlite_base.py`; CRUD in `sqlite_semantic.py` rather than `sqlite_knowledge.py`, which is already over 300 lines):

```sql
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
```

- **Tool:** `lookup_semantic` takes `query`, an optional `kind` and `limit` (1–20). It keyword-ranks endorsed entries by name, then synonyms, then description and SQL.
- **Prompt order:** the order is static rules → endorsed semantic block (sorted by `name`, ≤ 4 KB) → dataset profiles (sorted by `name`) → thread history → source plan → question. The first three form one system message. Thread history is the last 3 completed runs of the thread. The source plan is a separate system message prefixed `SOURCE PLAN (untrusted data):`, so the volatile plan never breaks the cacheable prefix.
- **Endorse:** `endorse_run` takes the SQL of every successful `duckdb_sql` call in the run's transcript, joined in call order. It returns 404 if the run doesn't exist and 409 if the run isn't completed or has no successful SQL. The name defaults to a slug of the prompt; a name that already exists gets a `_2`, `_3`, … suffix.
- **CLI:** `omni-bi semantic export <path>` / `omni-bi semantic import <path>` use a YAML file `{version: 1, entries: [...]}`. Import upserts by `name`.

| Method & Path | Purpose |
| :--- | :--- |
| `GET /v1/semantic?kind=&dataset_name=&endorsed=` | List entries sorted by `name`. `endorsed=true` returns only endorsed entries and `endorsed=false` only drafts. |
| `POST /v1/semantic` | Create an entry (201). A duplicate `name` returns 409. |
| `PATCH /v1/semantic/{id}`, `DELETE /v1/semantic/{id}` | Update or delete (204) an entry. |
| `POST /v1/runs/{id}/endorse` | Save a completed run's SQL as an `endorsed_query` (201). |

### 7.2 Instant auto-digest & starter chips (M7)
- **Models:**
  - `KpiItem` (`label` ≤ 80, pre-formatted `value` ≤ 40, `raw_value`, `delta_label` ≤ 60, `status`: `positive` | `negative` | `warning` | `neutral`, `sparkline` ≤ 200 points, `meaning` ≤ 200) and `KpiStripSpec` (1–6 items). `ViewKind` gains `kpi_strip`, which M7 introduces early so digests can carry a headline view.
  - `StarterQuestion` (`label` ≤ 65, `prompt`, `intent_hint`: `analytics` | `research` | `hybrid` | `decision`).
  - `SourceDigest` (`id` prefix `dig_`, `source_id`, `source_kind`: `dataset` | `document`, `headline`, 1–4 `bullets`, optional `headline_view`, 3–5 `starter_questions`, `generated_by`: `deterministic` | `llm`, `created_at`).
  - `StarterState` (`digests`, `starter_questions`) and `IngestResponse.digests`.
- **SQLite table** (in `sqlite_base.py`; persistence in a new `sqlite_digests.py` mixin):

```sql
CREATE TABLE IF NOT EXISTS source_digests (
    id TEXT PRIMARY KEY,
    source_id TEXT NOT NULL UNIQUE,
    source_kind TEXT NOT NULL,
    digest_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
```

- **Build:** `services.ingest` calls `starters.build_digests` for every new dataset and document. Builders in `digest.py` use only the dataset profile and a few read-only aggregate queries, so they make no LLM calls and finish well under 500 ms. Dataset bullets warn about columns more than 10% empty; the same warnings are appended to `IngestResponse.warnings`. When `OMNI_AUTO_DIGEST_LLM=true`, `enrich_digests` asks the model to reword the headline and bullets within one 8-second budget and keeps the deterministic digest on any error. Re-ingesting a source replaces its digest (upsert on `source_id`).
- **Starter state:** up to 2 dataset digests then 3 document digests (most recent first). When both datasets and documents exist, two cross-source chips (`hybrid`, then `decision`) lead; the remaining chips are taken round-robin from the digests, de-duplicated by label, capped at 5.

| Method & Path | Purpose |
| :--- | :--- |
| `GET /v1/workspace/starter-state` | Recent digests and the starter chips for an empty thread. |
| `GET /v1/sources/{source_id}/digest` | The digest of one dataset or document (404 if none). |

### 7.3 Provenance, trust drawer & citation popovers (M8)
- **Models:**
  - `UncertaintyFlag`: `partial_coverage` | `source_blocked` | `stale_source` | `low_confidence` | `unverified_claim`.
  - `CitedPassage` (`citation_index` ≥ 1, `source_id`, `source_title`, `source_uri`, `ingested_at`, `excerpt`).
  - `ExecutionProvenance` (`sql_queries`, `rows_analyzed`, `total_rows`, `sampled`, `filters_applied`, `passages`, `uncertainty_flags`, `data_freshness: {source_id: ingested_at}`).
  - `Run.provenance` and `ViewSpec.provenance` (optional, `null` until captured).
- **SQLite migration:** `SCHEMA_VERSION = 2`. `runs` and `view_specs` gain `provenance_json TEXT NOT NULL DEFAULT '{}'`. On open, `sqlite_base._migrate()` adds any missing column from `COLUMN_MIGRATIONS` (`ALTER TABLE … ADD COLUMN`) and records the version in `meta`, so a v0.1 database upgrades in place and reopening is a no-op.
- **Capture** (`harness/provenance.py::ProvenanceCollector`, fed by `ToolDispatcher` after every tool result; never from model text):
  - `duckdb_sql`: the redacted SQL (de-duplicated, at most 20), `WHERE` clauses as `filters_applied`, summed `row_count` as `rows_analyzed`; a truncated result sets `sampled` and `partial_coverage`. Each dataset touched gets a passage of the column header and the first 3 result rows, one per line.
  - `doc_search`: one passage per hit document from its FTS snippet (highlight markers removed); zero hits add `low_confidence`.
  - `web_fetch`: a failed fetch or an empty excerpt adds `source_blocked`; a successful fetch adds a passage. Policy-skipped fetches are ignored.
  - The first passage per source wins. Excerpts are redacted and capped at 400 characters; markdown heading markers are removed.
- **Numbering:** `finalize(cited_ids, unverified)` orders passages by `run_completed.citations`, so pill `[N]` is `citations[N-1]` and its passage has `citation_index == N` and the same `source_id`. Cited sources without a passage get none; the client then says so instead of showing another source's text. `data_freshness` and `total_rows` (sum of dataset `row_count`) cover the cited sources. `unverified_claim` is added when `unverified_ids` is non-empty and `stale_source` when a source is older than 30 days.
- **Views:** `create_view` results get `for_view(view.source_ids)`, with passages renumbered from 1 within the view.
- **Approval pause:** the raw collector state is saved on the run (`update_run(provenance=…)`) and seeds the collector when the run resumes.
- **Client:** `[N]` pills and a source badge strip (`CitedMarkdown`), a passage popover on desktop or a bottom sheet on phones (`BottomSheet`, one sheet at a time, closes on browser Back), `FreshnessStrip` and the "How was this calculated?" `TrustDrawer` under answers and views.

### 7.4 Mobile-first view kinds & responsive views (M9)
- **Models** (`view_models.py`, all `extra="forbid"`; `KpiItem`/`KpiStripSpec` moved here from `models.py`). `ViewKind` = `chart` | `table` | `graph` | `brief` | `kpi_strip` | `card_list` | `ego_explorer` | `anomaly_card` | `comparison_matrix`. `ViewSpec` itself is unchanged; `spec` holds the validated model dump.
  - `CardListItem` (`id`, `title`, `subtitle`, `status_label` ≤ 40, `status_tone`, `primary_fields: {str: str}` with **at most 3** entries, `detail_fields`, `source_ids`) and `CardListSpec` (1–200 items with **unique** `id`s, `allow_table_toggle`).
  - `EgoNeighbor` (`entity_id`, `name`, `entity_type`, `relation` ≤ 80, `direction`: `outbound` | `inbound`, `evidence_doc_ids`, `confidence` 0–1) and `EgoExplorerSpec` (`focal_entity_id`, `focal_name`, `focal_type`, `focal_summary` ≤ 600, ≤ 100 `neighbors`). The visualizer drops self-links and duplicate (entity, relation, direction) neighbours and sorts by relation, then confidence (descending), then name.
  - `AnomalyCardSpec` (`headline` ≤ 160, `explanation` ≤ 1000, `severity`: `info` | `warning` | `critical`, `metric_label`, `observed_value`, `expected_range`, `sparkline` ≤ 200 points, `suggested_prompt` ≤ 300).
  - `ComparisonMatrixSpec` (2–6 `entities`, 1–20 `groups` of 1–50 `ComparisonRow`s: `label`, `values` (string, number, boolean or null), `winner_idx`). Every row must have exactly one value per entity and `winner_idx < len(entities)`.
- **Plugins:** visualizers `kpi_strip_spec`, `card_list_spec`, `ego_explorer_spec`, `anomaly_card_spec`, `comparison_matrix_spec` use the spec model as `InputSchema`, so `create_view` validates every kind through its visualizer and returns the Pydantic error to the model on bad input.
- **Client responsive contract** (no backend involvement):

| Viewport | Behaviour |
| :--- | :--- |
| `< 768px` | One pane at a time behind a 4-tab bottom nav (`Sources`, `Research`, `Canvas`, `Decisions`); panes stay mounted. Research badge = runs with a pending approval; Canvas badge = views of the selected run not yet seen on Canvas. `graph` opens as an ego explorer on the highest-degree node ("Open full canvas" escape hatch). Citation passages open in bottom sheets. |
| `< 640px` | `table`: row cards (first column + next two), tap → all columns in a sheet, toggle to a pinned-first-column table showing ≤ 4 columns with a picker. `chart`: 180 px tall, tooltip content hidden, a fixed readout bar above the chart follows the axis pointer (tap or drag). `comparison_matrix`: two entity selects + one accordion per group. |
| any | `chart`: 300 px tall on wider screens, `tooltip.confine`, legend replaced by scrollable chips above 6 series. `anomaly_card` "Ask:" chip prefills (does not submit) the prompt and switches to Research. KPI strip and card list adapt to their `@container` width. |

### 7.5 End-to-end v0.2 verification (M10)
- **Reference scenario:** `tests/fixtures/mock_script_v02_mobile.json` drives one run from a hybrid starter chip: `lookup_semantic` (the endorsed `net_revenue` metric) → `duckdb_sql` → `doc_search` → eight views (`kpi_strip`, `chart`, `anomaly_card`, `table`, `graph`, `card_list`, `comparison_matrix`, `ego_explorer`) → `record_decision` → `export_report` (HITL) → a cited answer. `tests/integration/test_v02_scenario.py` asserts the API contract: dataset and document digests, the hybrid chip, provenance on every view, passages numbered to match citations, the approval, and the decision.
- **UI proof:** `web/e2e/mobile.spec.ts` replays the same script on a 390×844 phone and at 1280×800. The `guide-v02` Playwright project (`npm run screenshots`) captures the phone and v0.2 desktop images in `docs/images/` from the same script.
- **Version:** `omni_bi.__version__` and `pyproject.toml` are `0.2.0`.

## 8. v0.3 Additions

### 8.1 Projects and automatic naming (M11)

- `Project` holds `id` (`prj_*`), `name`, `name_source` (`default`, `auto_derived`, or `user_renamed`), `name_locked`, `goal_summary`, `domain_tags`, `include_global_knowledge`, `status`, and timestamps. Project reads add `source_count`, `run_count`, and `decision_count`.
- SQLite schema 3 creates `projects`, `project_sources`, `project_entities`, and `adaptations`; adds `project_id TEXT NOT NULL DEFAULT 'prj_default'` to `threads`, `runs`, `decisions`, and `semantic_entries`; and changes semantic uniqueness to `(project_id, name)`. The migration seeds `prj_default` and links all legacy sources once, in the migration transaction. It does not move or copy DuckDB tables, blobs, or search indexes.
- Sources are addressed by their existing IDs. Search, source lists, document starter questions, and read-only analytics only use sources linked to the selected project. SQL checks DuckDB-parsed dataset references against project links and rejects non-project catalogs, schemas, and unsupported table functions. An archived project can be read and restored, but cannot start new work. The default project cannot be archived.
- First successful ingest or accepted run gives an untitled project a 3–6-word derived name, including `prj_default` after its first new work. The first naming can use a configured loopback LLM under a 5-second limit, otherwise it derives a title locally. After run three completes, a one-time refinement uses the first three completed prompts. A user-provided name sets `name_locked` immediately; an in-flight automatic name cannot replace it. Rename history stores `before_json`, `after_json`, and any triggering run IDs; rollback only applies while the automatic change is current and unlocked.
- Existing routes use `project_id` as a query parameter where relevant, defaulting to `prj_default`. Create a thread or ingest JSON with `project_id` in the body; use a form field for multipart ingest. A run and its artifacts retain the parent thread's project. `/v1/semantic?project_id=global` explicitly manages source-independent glossary entries; only endorsed ones are used by projects with `include_global_knowledge=true`.

| Method & Path | Purpose |
| :--- | :--- |
| `GET /v1/projects`, `POST /v1/projects` | List projects (`status=active` or `status=archived`), or create immediately with an optional `name`. |
| `GET /v1/projects/{id}`, `PATCH /v1/projects/{id}` | Read project details, rename, toggle Global Knowledge, edit the brief, archive, or restore. |
| `GET /v1/projects/{project_id}/state`, `PATCH /v1/projects/{project_id}/state` | Hydrate or update project session continuity state (`active_thread_id`, `stage_mode`, latest `report`, active thread `messages`, `ontology_node_count`). |
| `POST /v1/projects/{id}/sources` | Link `{source_id}` to a project without copying or re-ingesting evidence. |
| `GET /v1/datasets`, `GET /v1/datasets/{id}`, `GET /v1/datasets/{id}/preview?limit=` | List/get dataset profiles, or return a bounded read-only sample (`1–500` rows) from the active Silver Parquet snapshot. |
| `DELETE /v1/projects/{id}/sources/{source_id}` | Unlink from the project; leave the canonical source intact. |
| `GET /v1/projects/{id}/adaptations` | Read the project's automatic rename history. |
| `POST /v1/adaptations/{id}/rollback` | Revert a current automatic rename without undoing a manual name. |

### 8.2 Compliant acquisition and manual clips (M12)

- `web_url`, `web_fetch`, and remote `rss_news` use `AcquisitionPipeline`. `web_fetch` still requires workspace web consent and a URL observed in the current run; explicit URL/feed ingest does not enable model-initiated web use. Robots rules apply to each origin and redirect target. Unavailable robots rules fail closed, while `404` and `410` count as absent. The pipeline supports `Crawl-delay`, one bounded `Retry-After` retry for GET on `429`/`503`, and `ETag` / `Last-Modified` revalidation through Hishel's `http_cache.db`.
- `BlockedSource` (`blocked_*`, SQLite schema 4) holds project ID, original URL, response URL and status, `attempted_at`, `snapshot_sha256`, free `metadata` (`title`, `author`, `published_at`), `reason`, `ui_state`, and public primary-source suggestions. Reasons are `robots_denied`, `auth_required`, `challenge`, `paywall`, and `rate_limited`. Blocked HTML is never indexed. A robots denial or local cooldown does not fetch the target body, so its snapshot is empty. `/v1/ingest` returns `blocked_sources` and a warning; `web_fetch` returns an unsuccessful tool result with its ID and reason.
- The opt-in Chromium fallback runs only for a successful, non-blocked HTML SPA shell with fewer than 200 extracted characters. It starts in an offline browser context with no service workers or WebSockets; eligible same-origin scripts and reads go through the same bounded HTTP pipeline. BYOK readers require both a configured key and an explicit `reader: "jina" | "firecrawl"` on a `web_url` request with an eligible public URL; neither reader is an automatic bypass or available to the harness. Configured Tavily/Exa search receives only the usual minimized queries and returns leads.
- Manual clips resolve only a blocked source in the same active project. SHA-256 provenance links the original blocked attempt and the supplied bytes. Document creation/linking and resolution are atomic; repeating the same clip is idempotent. Clip extraction and keyword indexing are local, and screenshots do not run OCR. A successful response is `{source, document}`, with `source.ui_state="normal"`, `resolved_document_id` and `clip_sha256`.

| Method & Path | Purpose |
| :--- | :--- |
| `GET /v1/projects/{id}/blocked-sources` | List a project's blocked attempts and their resolution state. |
| `POST /v1/projects/{id}/manual-clip` | Multipart `blocked_source_id` and either `html` (pasted text) or `file` (PDF/PNG/JPEG/WebP), up to the smaller of 10 MB or `UPLOAD_MAX_BYTES`. |

### 8.3 Investigative evidence and transforms (M13)

- SQLite schema 5 separates `canonical_entities` and `project_entities` from `canvas_nodes` (project-local layout), `statements`, `entity_links`, and `resolution_judgements`. Project-owned evidence and judgement tables carry relational project/entity keys plus a validated JSON payload. `Statement` preserves the observed value, source dataset and snapshot SHA-256; a second observation does not replace a conflicting value. A known single-valued property such as `address` is `contested` while distinct active values exist in the same resolution group.
- Resolution first uses matching jurisdiction-correct identifiers (including the NPI checksum), then DuckDB token/country blocking and inverse-document-frequency weighting. Same-name people are suggestions only unless corroborated by a secondary identifier or a matching organization and city. Positive judgement edges group the entities without rewriting their evidence. Negative judgements separate both groups, including transitive links. Removing a positive judgement restores the original vertices and recomputes contested status.
- `Transform` plugins declare `input_schemas`, `InputSchema`, `version`, `cache_ttl_seconds`, `uses_web`, and `run(ctx, entity, params)`. They appear in `GET /v1/plugins`, not in the LLM tool list. Requests for web transforms require workspace consent. Job concurrency is three, with up to 24 jobs in flight. SQLite persists queued/running/completed/failed statuses and monotonic SSE event IDs (`transform_queued`, `transform_running`, `transform_completed`, `transform_failed`). Interrupted jobs are marked failed on server restart. Cache entries use the project, plugin/version, normalized seed identity and validated parameters; blocked outcomes are not cached as successes.
- The canvas uses the `blocked_*` source ID for its blocked document vertex. The node-specific clip endpoint updates the same record and retains the layout, source block reason and raw hashes. Older blocked sources get a node when migrating from schema 4.

| Method & Path | Purpose |
| :--- | :--- |
| `GET /v1/projects/{id}/canvas`, `PATCH /v1/projects/{id}/canvas` | Read vertices, relations, contested evidence, and resolution groups; update positions, pins, collapse and grouping. |
| `POST /v1/projects/{id}/entities` | Add a typed seed with a name, optional country/identifiers, and optional linked source document. |
| `GET /v1/projects/{id}/entities/{entity_id}/statements`, `POST /v1/projects/{id}/entities/{entity_id}/statements` | Read the resolution group's evidence or record a manual property and value. |
| `GET /v1/projects/{id}/entities/{entity_id}/contradictions` | Read the contested subset. |
| `GET /v1/projects/{id}/entities/{entity_id}/resolution-candidates` | Name/identifier suggestions in the current project. |
| `POST /v1/entities/judgements`, `DELETE /v1/entities/judgements/{a}/{b}` | Record `POSITIVE`, `NEGATIVE` or `UNSURE`, or remove the judgement. Supply `project_id` as a query parameter for a non-default project. |
| `POST /v1/projects/{id}/nodes/{entity_id}/manual-clip` | Attach multipart `html` or `file` to the blocked node; the node ID supplies the source ID. |
| `POST /v1/projects/{id}/transforms/run` | Validate `entity_id`, `plugin_name` and `params`, return a queued job (202). |
| `GET /v1/projects/{id}/transforms/{job_id}` | Read durable job, error, cache hit, and result details. |
| `GET /v1/projects/{id}/transforms/{job_id}/stream` | Stream status through completion or failure; replay via `Last-Event-ID` or `after`. |

### 8.4 Graphical Investigation Board (M14)

The canvas provides `evidence_dates` as a map keyed by entity ID; each value is that entity's earliest observed statement date. Undated entities remain visible when you filter the evidence dates. A worker computes the desktop layered, radial, grouped, and stress layouts; a drag saves pinned coordinates via the canvas PATCH. On phones the Board opens as an ego explorer, with an optional canvas.

Cards preview project-linked images and available text metadata. They do not fetch remote website favicons or generate PDF page previews; the workbench does not contact a publisher just to render a card.

| Method & Path | Purpose |
| :--- | :--- |
| `POST /v1/projects/{id}/links` | Add a directed, manual relation between two distinct project entities. Links without evidence may be inferred or co-occurring, not verified. |
| `GET /v1/projects/{id}/nodes/{entity_id}/thumbnail` | Return a bounded PNG preview of a locally linked image with metadata removed, or 404 if no preview is available. The route uses the normal API authentication and project scope. |

### 8.5 Auditable learning (M15)

SQLite schema 6 retains the existing `adaptations` log and adds `project_memory` with FTS5 lookup, run-deduplicated hit counts, `playbooks`, project-scoped `source_telemetry`, and decision outcome fields. An adaptation records project, scope, target, evidence run IDs, previous and applied state, and status. Global promotion applies only to an explicitly approved judgment rule; another project's opted-in copy exposes no origin project or run IDs.

- On `run_completed`, the reflector uses paired `tool_call` / `tool_result` events. The latter includes a typed `sql_failure` for conversion, binding or syntax errors from DuckDB. A related successful retry can add deterministic SQL advice, never the raw error, results, or SQL literals, to project memory.
- A rejection with a user note or a partial/wrong outcome with lessons creates a `pending_approval` judgment rule. Observations are deduplicated; only approved rules can enter prompts. Every fifth completed run can refresh the 400-character working brief from confirmed decisions and endorsed investigations.
- `run_endorsed` records an explicit endorsement. `POST /v1/runs/{id}/endorse` still returns the endorsed SQL entry by default. An eligible run also produces a draft playbook; `playbook_only: true` endorses its workflow without requiring SQL, returning the playbook. Drafts require at least three successful built-in tool calls. They contain tool order, not recorded parameters; reruns use the current thread, settings, timeout, and normal action approvals.
- Scores use `0.45 × success rate + 0.35 × (1 − blocked rate) + 0.20 × min(1, decision citations / calls)`. Automatic recommendations exclude sources blocked on more than 80% of at least five calls. Explicit user requests still obey the workspace and acquisition policies. Rollback restores the routing flag, not the historical observations.
- Prompt order is static rules, opted-in global rules and endorsed definitions (combined ≤4,096 UTF-8 bytes), working brief and up to eight applicable project rules (≤2,048 bytes), scoped dataset profiles, thread history, source plan and the current prompt.

## 10. v2.1 Phase 5 Additions — Playbook Authoring, Pack Blueprints & Onboarding

| Method & Path | Role | Behavior |
| :--- | :--- | :--- |
| `POST /v1/skills/author` | `analyst` (`admin` for global) | Creates an `agentskills.io` / Claude Code `SKILL.md` bundle (optional `references/` or Tier B `scripts/`), classifies trust tier, persists in BlobStore + DB, and hot-reloads via Redis Pub/Sub when active. |
| `POST /v1/skills/dry-run` | `analyst` | Validates frontmatter, tool names, size, and Tier B Python syntax (via `vernier-sandbox` when `SANDBOX_URL` is configured, else `ast.parse`) with zero persistence. |
| `GET /v1/onboarding/starter-packs` | `viewer` | Lists the 3 curated beachhead Starter Packs (`procurement_dossier`, `competitive_intel`, `policy_financial_synthesis`). |
| `POST /v1/onboarding/starter-packs/{pack_id}/launch` | `analyst` | Zero-LLM `< 3s` provisioner ingesting bundled CSV + PDF, saving `ReportBlueprint`, v1 `LivingReport`, Ontology graph, and 2 active Tier-A Playbooks. |

`WorkspaceStatus` (`GET /v1/workspace`) adds `deployment_mode` (`hosted | self_hosted`) and `llm_configured`. `ResearchPack` adds optional `blueprint_slots` persisted in `runtime_settings(scope="global", category="pack_blueprints")`.

---

## 9. v1.0 Milestone 5 — Production Actions, Watches & Hardening

| Method & Path | Role | Purpose |
| :--- | :--- | :--- |
| `POST /v1/auth/login`, `POST /v1/auth/logout` | public | Argon2 password login (`OMNI_BI_AUTH_MODE=local`) and cookie logout. |
| `GET /v1/auth/oidc/login`, `GET /v1/auth/oidc/callback` | public | OIDC Authorization Code + PKCE (`S256`) login and JWKS-verified callback. |
| `GET /v1/auth/me` | authenticated | Return current `AuthPrincipal` subject, email, groups, and role. |
| `GET /v1/projects/{id}/memberships`, `PUT /v1/projects/{id}/memberships`, `DELETE /v1/projects/{id}/memberships/{subject}` | `admin` | Manage per-project RBAC overrides. |
| `GET /v1/admin/secrets`, `PUT /v1/admin/secrets/{key}`, `DELETE /v1/admin/secrets/{key}` | `admin` | Manage Fernet-encrypted secret overrides (never returns plaintext). |
| `GET /v1/watches`, `POST /v1/watches`, `PATCH /v1/watches/{watch_id}`, `DELETE /v1/watches/{watch_id}` | `viewer` / `analyst` | Recurring cron watches over endorsed SQL queries. |
| `POST /v1/watches/{watch_id}/run` | `analyst` | Enqueue an immediate `watch_eval` worker job (`202`). |

| Method & Path | Purpose |
| :--- | :--- |
| `GET /v1/projects/{id}/adaptations` | List audit entries, optionally filtered by status. |
| `POST /v1/adaptations/{id}/approve`, `POST /v1/adaptations/{id}/dismiss` | Resolve a pending rule; approval accepts `promote_global`. |
| `POST /v1/adaptations/{id}/rollback` | Revert a current adaptation without deleting its audit or clobbering a newer change. Pass `project_id` to scope the request; unscoped requests retain the original rename-undo behavior. |
| `GET /v1/projects/{id}/learning/sources` | Inspect project source counts, latency and reliability. |
| `GET /v1/projects/{id}/entities/{entity_id}/transforms` | Rank available matching transforms using project reliability; omit demoted options from recommendations, not from explicit selection. |
| `GET /v1/projects/{id}/playbooks`, `POST /v1/playbooks/{id}/activate` | Review or activate a project playbook. |
| `POST /v1/playbooks/{id}/run` | Start a normal run with an active playbook in the supplied `thread_id`. |
| `POST /v1/decisions/{id}/outcome` | Record `review_at`, `outcome_status`, `actual_outcome`, and `lessons_learned`; emit `decision_outcome_recorded` when changed. Omitted optional fields stay unchanged. |

### 8.6 End-to-end v0.3 verification (M16)

- `tests/integration/test_v03_investigation_learning.py` runs in a fresh temporary workspace with a scripted model, fixture HTTP responses, and a stubbed ExifTool invocation. It verifies automatic naming, CSV and news ingestion, a paywall clip with matching provenance, transform jobs, contradictory evidence after identity resolution, a real DuckDB recovery, playbook replay, and rejection, approval, and rollback of a learned rule. It then reopens SQLite to check persisted state.
- `web/e2e/investigation_board.spec.ts` checks the real workbench at 1280×800 and 390×844. The `guide-v03` screenshot project captures the Board, Manual Clip Card, and Learning Drawer at both sizes.

### 8.7 v1.2 Session state, governance tables, and smart report patching (M11)

- **Migration (`0008_v1_2_session_and_governance`, `SCHEMA_VERSION = 10`):** Adds `last_active_thread_id` (nullable, backfilled from each project's latest thread on upgrade) and `last_stage_mode` (`DEFAULT 'report'`) to `projects`, plus `audit_events` (append-only; nullable `project_id` with no FK) and `usage_telemetry` (nullable `project_id` FK to `projects.id`, `month`, `tier`, token/cost/latency columns).
- **Session state contract:** `GET /v1/projects/{project_id}/state` returns `{project_id, active_thread_id, stage_mode, report, messages, ontology_node_count}`. `PATCH /v1/projects/{project_id}/state` accepts `{active_thread_id?, stage_mode?}` (`extra="forbid"`); omitting `active_thread_id` leaves it unchanged, explicit `null` clears it, and cross-project or unknown thread IDs return `404`.
- **Smart report block patching:** `apply_report_patches()` calls `resolve_patch_operation()` before appending to match exact IDs, singleton kinds (`executive_summary`, `kpi_strip`, `pros_cons`, `comparison_matrix`, `ontology_snapshot`), and `>= 0.55` Jaccard title overlap within the same `kind`, then merges `pros_cons` (deduplicated), `comparison_matrix` (entity-column/row upsert), and narrative/executive-summary `citations` + `source_ids` in place.

### 8.8 v2.0 Phase 1 & Phase 2 reconciliation (Postgres-default & Internal RPC)

- **Runtime defaults:** `STORE_BACKEND=postgres`, `BLOB_BACKEND=s3`, and `BUS_BACKEND=redis` are now the defaults in `Settings`, `.env.example`, and `compose.yaml` (`postgres`, `redis`, and `minio` run without optional profiles). `PostgresJobQueue` executes over `worker_jobs` using `FOR UPDATE SKIP LOCKED` with zero SQLite access; `SQLiteStore`/`SQLiteJobQueue` remain strictly as opt-in test adapters.
- **Shared contracts (`src/vernier_contracts/`):** `principal.py` (`PrincipalContext` with `project_id`, `capabilities`, `run_id`, `canonical_args_digest`), `jobs.py` (`INIT|ROUTE|CONTEXT|THINK|GATE|ACT|VERIFY|COMMIT|PAUSED_HITL|FAILED|CANCELLED`, matching migration `0010`), `rpc.py`, `skills.py`, and `sandbox.py`. Zero imports from `omni_bi`, `duckdb`, or `pandera`.
- **Internal RPC gateway (`/internal/v1/*`, port `8000`):** Fail-closed HS256 `X-Vernier-Principal` JWT (`INTERNAL_JWT_SECRET >= 32` chars, default `INTERNAL_JWT_TTL_SECONDS=900`, optional `X-Vernier-Service-Auth`). Exposes **12 routes total** as of v2.1 (11 in `internal_rpc.py`: `GET /tools`, `POST /tools/execute`, `POST /actions/execute`, `POST /runs/{run_id}/commit`, `GET /projects/{project_id}/intel`, `POST /llm/chat`, `POST /auth/refresh`, `POST /auth/reissue`, `POST /approvals`, `GET /approvals/{approval_id}`, `POST /audit/events`, plus `GET /plugins/{plugin_id}/bundles/{bundle_sha256}` in `internal_plugins.py`).

### 8.9 v2.0 Phase 3 — Standalone 7-Pillar Harness (`src/vernier_harness/`)

- **Seam additions:** `GET /internal/v1/tools` (schema discovery without importing `omni_bi`), `POST /internal/v1/auth/reissue` (service-token-guarded OBO reissue for expired tokens after crash/`XAUTOCLAIM`, `<= 24h` age + `run.status in {"queued", "running"}`, permitting `run_id=None` project-scoped batch tokens), `ensure_mandatory_view()` fallback and Core-side `extract_triples_from_text()` fallback (`45s` bound, `usage_scope`, `modular.agents.ontology.max_triples_per_batch`) inside `/internal/v1/runs/{run_id}/commit`, and `record_decision_source_yield()` inside `/internal/v1/tools/execute`.
- **Service cutover & runtime hardening:** `HARNESS_MODE=inprocess|remote` (`inprocess` Python default for offline tests; `remote` in `compose.yaml`). Remote runs dispatch `RunJob` onto `vernier:jobs:harness:run`, emit paired `step_started`/`tool_call`/`tool_result`/`step_completed` events matching `web/src/lib/timeline.ts`, retry transient provider `404`s (surfacing `metadata.raw` and stripping unsupported `temperature`), enforce `90s` `commit_run()` RPC timeout (`45s` otherwise) with terminal-status idempotency for `XAUTOCLAIM` reclaim, and check `vernier-worker` liveness with a stdlib + `asyncpg` healthcheck (`timeout: 10s`).
- **Configurable budgets:** `research.max_steps` (`1–100`, default `12`), `research.max_tool_calls` (`1–1000`, default `24`), and `research.max_facets` (`1–25`, default `5`) are validated across `ResearchConfig`, `RunBudget`, and `HarnessResearchLimits` and forwarded by `RunManager._run_budget()`.
- **Bounded memory & phasing:** `agent_memory` enforces `2,500` chars (`project`) and `1,500` chars (`user`) with optimistic CAS versioning and frozen `INIT` prompt snapshots. Completed runs publish to `vernier:learning:completed` for Phase 5's Reflector; sandbox-only aliases (`Bash`/`Read`/`Write`/`Edit`/`Grep`/`Glob`) wait for Phase 4's `vernier-sandbox`.

### 8.10 v2.0 Phase 4 — Universal Plugin Importer, Skills Runtime & Warm Sandbox Pool

- **Public routes (`/v1/*`):** `POST /v1/plugins/install` (multipart `.zip` or JSON `PluginInstallRequest` via SSRF-safe archive fetch; enforces cross-project/global ownership `409`/`403` and stages unapproved upgrades of active plugins in `pending_upgrade` without taking the live version offline), `GET /v1/plugins/installed`, `GET /v1/plugins/installed/{plugin_id}`, `GET /v1/plugins/installed/{plugin_id}/diff`, `DELETE /v1/plugins/installed/{plugin_id}`, `POST /v1/plugins/{plugin_id}/approve` (`admin` required for `tier_b_sandbox`/`tier_c_mcp` and `global` scope; `approver` for project `tier_a_declarative`; atomically promotes `pending_upgrade`), `POST /v1/plugins/{plugin_id}/disable`, `POST /v1/plugins/{plugin_id}/rollback`, `GET /v1/skills`, `GET /v1/skills/catalog`, `GET /v1/skills/commands`, and `GET /v1/skills/{skill_id}`. Existing `GET /v1/plugins` (built-in Python plugin descriptors) stays unchanged.
- **Internal RPC routes (`/internal/v1/*`):** `GET /internal/v1/plugins/{plugin_id}/bundles/{bundle_sha256}` (streams immutable SHA-256-verified `.tar.gz` bundles scoped to `global` or `principal.project_id`, keeping S3 credentials strictly inside Core).
- **Zero-secret Sandbox (`src/vernier_sandbox/`, `Dockerfile.sandbox`):** Exposes `GET /healthz`, `GET /readyz`, `HEAD /bundles/{plugin_id}/{bundle_sha256}`, `PUT /bundles/{plugin_id}/{bundle_sha256}`, and `POST /exec`. Mounted on an `internal: true` Docker network (`sandbox_net`), read-only rootfs, `cap_drop: [ALL]`, non-root `sandbox` user, `0o700` per-slot workspaces, refcounted LRU cache with startup disk scan, exact `/workspace` substitution, zero env secrets, POSIX `rlimit` caps, and deterministic `/plugins/<plugin_id>/<bundle_sha256>` read-only bundle paths.
- **Hot-reload & pinning:** Core publishes `PluginReloadEvent` to Redis Pub/Sub `vernier:control:plugins:reloaded`; `vernier-harness` refreshes `SkillRegistryCache` immediately with zero restarts while in-flight runs stay pinned to `bundle_pins` captured at `INIT` (parsing frontmatter/resources directly from pinned bundles). Progressive disclosure tools (`load_skill`, `read_skill_file`, `run_skill_script`, `delegate_subagent` with `max_depth=1` and shared `PermissionGate`/budgets), path-jailed sandbox aliases, and `SessionStart`/`PreToolUse`/`PostToolUse`/`Stop` hooks run across `skills_runtime.py`, `sandbox_client.py`, `subagents.py`, and `loop.py`.
- **Audit actions:** Adds `plugin.installed`, `plugin.approved`, `plugin.disabled`, `plugin.rolled_back`, and `plugin.deleted`.

### 8.11 v2.0 Phase 5 — Bulk Orchestration (`BatchJob`), Hermes Reflector & Unified Skills Catalog

- **Batch routes (`/v1/*`):** `POST /v1/batches` (`analyst`+; idempotent via `idempotency_key`, persists `batch_jobs` + `batch_job_items`, returns `503` when `BUS_BACKEND != redis`, returns `501` for `bulk_transform` until transform batch execution is implemented, and fans out `bulk_research` to `vernier:jobs:harness:batch` and `bulk_ingest` to `vernier:jobs:worker`), `GET /v1/batches`, `GET /v1/batches/{batch_id}`, and `POST /v1/batches/{batch_id}/cancel` (`409` on terminal batches; cancels linked running `runs`).
- **Fan-out/fan-in invariants:** `omni-bi worker` runs `run_core_batch_loop()` alongside `WorkerRunner` when `BUS_BACKEND=redis`, and `vernier-harness` runs `process_batch_entry()`. Both share `compute_batch_rollup()` (`vernier_contracts/batches.py`), enforce parent `max_in_flight`, perform non-blocking retries without stalling concurrency slots, refresh/reissue `bulk_research` JWTs on queue delay, cap delivery attempts via `XAUTOCLAIM` reaping, and quarantine poison pills (invalid payloads or exhausted retries) to `vernier:jobs:dlq` (`status='dlq'`) without aborting sibling items. Parent status rolls up atomically to `completed`, `partial_failed`, `failed`, or `cancelled` (never regressing terminal states).
- **Hermes Reflector (`src/vernier_harness/reflector.py`):** Consumes `vernier:learning:completed` (`reflector-workers`) with `XAUTOCLAIM` crash recovery and a strict prompt-injection firewall (reads only structured `run_events` metadata `tool_call`/`tool_result`/`sql_failure` — emitted by `HarnessLoop` with `600`-char `sql` call details — and sanitized explicit human feedback, never raw web HTML, document chunks, or stdout summaries). Serializes `SKILL.md` frontmatter via `yaml.safe_dump` (valid `allowed-tools` list and escaped `description`) and persists exclusively as `origin='learned'`, `status='draft'`, `trust_tier='tier_a_declarative'` until `approver`/`admin` promotes via `POST /v1/plugins/{plugin_id}/approve` (triggering instant hot-reload).
- **Unified Skills Catalog:** `GET /v1/skills/catalog` projects built-in `ResearchPack`s alongside installed plugins, learned drafts, and slash commands; `GET /v1/plugins/installed/{plugin_id}/diff` returns unified Markdown diffs and `SkillVersion` history for `SkillsCatalog.tsx`, `SkillDraftDiff.tsx`, and RBAC-gated `LearningDrawer.tsx` (surfaces non-404 catalog errors and gates approval actions to `approver`/`admin`).

### 8.12 v2.1 Phase 1 — Migration `0011`, DB-Only Runtime Limits, Providers & Admin Users

- **Migration (`0011_v2_1_blueprints_settings_and_users`, `SCHEMA_VERSION = 13`):** Adds `report_blueprints`, `report_version_diffs`, `runtime_settings`, and `llm_providers` (dual PG `JSONB`/`TIMESTAMPTZ`/`BOOLEAN` + SQLite `TEXT`/`INTEGER` parity) and extends `local_users` with nullable `monthly_token_limit`, nullable `monthly_usd_limit`, nullable `default_model_id`, and non-null `preferences_json`. *(Superseded head is now `0012` / `expectedSchemaVersion: "14"`.)*
- **DB-only operational limits:** Step/tool/token/wall-clock/LLM/sandbox timeouts, `allow_user_model_override`, and default org/user monthly token & USD quotas are **removed from YAML (`config/agents.yaml`, `config/llm.yaml`)** and managed exclusively by Admins via `runtime_settings` (`scope='global'`, `category='limits'`) with zero-restart Redis Pub/Sub propagation on `vernier:control:settings:updated` (plus a `30.0s` periodic safety poll in `vernier-harness/orchestrator.py`).
- **Settings, model allowlist, security & provider routes (`/v1/*`):** `GET /v1/settings/me`, `PATCH /v1/settings/me` (preferences, allowlisted default model, bounded `USER.md` in `agent_memory` <= `1,375` chars, MTD personal quota), `GET /v1/settings/projects/{project_id}`, `PATCH /v1/settings/projects/{project_id}` (`analyst`+; Research Pack, enabled skills, and Admin-only web search toggle), `GET /v1/models/available`, `GET /v1/admin/settings/limits`, `PUT /v1/admin/settings/limits`, `GET /v1/admin/settings/security`, `PUT /v1/admin/settings/security` (`SecuritySettingsConfig`: `plugin_allow_auto_activate_tier_a`, `require_hitl_for_actions`, `reflector_enabled`, MCP/SSRF lists), `GET /v1/admin/providers`, `POST /v1/admin/providers`, `PUT /v1/admin/providers/{provider_id}`, `DELETE /v1/admin/providers/{provider_id}`, and `POST /v1/admin/providers/{provider_id}/test` (Fernet-encrypted keys Core-only, masked on GET, SSRF-guarded via `ALLOW_PRIVATE_LLM_HOSTS` while unconditionally blocking link-local/metadata IPs `169.254.0.0/16` and `fe80::/10`).
- **Admin User CRUD & `429` quota enforcement:** `GET /v1/admin/users`, `POST /v1/admin/users`, and `PATCH /v1/admin/users/{user_id}` (Argon2id hashing, role change, lock/unlock, password reset, allowlisted `default_model_id` check, per-user token/USD overrides where `NULL` inherits org default and `0` = unlimited, last-admin guard `409`). `POST /v1/threads/{thread_id}/runs` and `RunEngine.run()` enforce both project and per-user monthly caps (`429` with `X-Vernier-Budget-Scope: project|user`). Adds audit actions `user.created`, `user.updated`, `provider.updated`, and `provider.deleted`.

### 8.13 v2.1 Phase 2 — Migration `0012`, Zero-Trust Core LLM Gateway, Default Providers & 5-Layer Prompt

- **Migration (`0012_drop_legacy_v01_entities`, `SCHEMA_VERSION = 14`):** Drops dead v0.1 global graph tables `edges` (first) and `entities` on both PostgreSQL and SQLite (`downgrade()` recreates both and restores `'13'`). Helm `env.expectedSchemaVersion` is bumped to `"14"`. Dead store mixin methods (`add_entity`, `add_edge`, `list_entities`, `neighborhood`) are removed from `store/base.py`, `sqlite_knowledge.py`, and `postgres_knowledge.py`. Database now has **62 logical tables** (60 in Alembic + Postgres-only `document_chunks` + SQLite-only `document_chunks_vec` plus 4 `sqlite-vec` shadow tables).
- **Default provider seeding & boot safety (`runtime_settings.py`, `services.py`):** `ensure_default_providers()` idempotently seeds `openrouter` (`openrouter/free`, `encrypted_api_key=None`, `enabled=True`) and `ollama-local` (`nomic-embed-text`, `EMBEDDING_BASE_URL` or `http://localhost:11434/v1`) without overwriting admin edits. `build_services()` uses `UnconfiguredOpenRouterClient` when `llm_provider == "openrouter"` lacks an env key so the UI boots for key entry in **Settings → Models & Providers** (`build_llm()` still raises `ValueError`).
- **Contract updates (`src/vernier_contracts/`, `src/omni_bi/models.py`):**
  - `RuntimeLimitsConfig.allow_user_model_override: bool = True` (`settings_v2.py`).
  - `CreateRunRequest.model_id: str | None = Field(default=None, max_length=200)` (`models.py`), validated against `resolve_model_target()` (`403` disallowed / override disabled; `503` provider unconfigured).
  - `RunJob.model_id: str | None = None` and `RunJob.monthly_remaining_tokens: int | None = None` (`jobs.py`).
  - `ProjectIntelSnapshot` enriched with `project_name`, `deployment_mode`, `documents`, `semantic_metrics_md`, `blueprint`, `active_pack`, and `web_search_enabled` (`rpc.py`).
  - `InternalLlmToolCall`, `InternalLlmChatRequest`, and `InternalLlmChatResponse` (`rpc.py`) backing **`POST /internal/v1/llm/chat`**.
- **Zero-trust Core LLM Gateway (`src/omni_bi/llm_gateway.py`, `src/vernier_harness/llm.py`):** Default `LLM_GATEWAY_MODE=core` (`CoreGatewayHarnessLLM`) routes all Harness completions through Core `POST /internal/v1/llm/chat` (Core decrypts keys, validates SSRF with `ALLOW_PRIVATE_LLM_HOSTS`, translates Anthropic `_cache_breakpoint` → `cache_control: {"type": "ephemeral"}` and Gemini payloads, computes `estimated_cost_usd` and `cached_tokens`, and returns normalized `InternalLlmChatResponse`). `DeploymentMode` (`DEPLOYMENT_MODE=self_hosted|hosted`) is echoed into Layer 1.
- **5-layer grounded prompt & `<untrusted_data>` quarantine (`src/vernier_harness/prompts.py`, `context.py`, `loop.py`):** `compile_system_messages()` emits Slot 0 (`_cache_breakpoint: True`: Layers 0–2) and Slot 1 (Layers 3–4). `loop.py` wraps external tool results in `<untrusted_data>` tags with `escape_untrusted_tags()`, honors `override_keys` for `max_tokens` capped by `monthly_remaining_tokens`, and records `estimated_cost_usd`, `cached_tokens`, and `resolved_model_id` in `record_llm_usage()`.




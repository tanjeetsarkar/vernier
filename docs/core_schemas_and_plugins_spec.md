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

class RunBudget(BaseModel):
    max_steps: int = 12
    max_total_tokens: int = 64_000
    timeout_seconds: int = 180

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
    budget: RunBudget = Field(default_factory=RunBudget)
    steps_used: int = 0
    tokens_used: int = 0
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
    budget_json TEXT NOT NULL,
    messages_json TEXT NOT NULL DEFAULT '[]', -- Persisted LLM message state for HITL resume
    steps_used INTEGER NOT NULL DEFAULT 0,
    tokens_used INTEGER NOT NULL DEFAULT 0,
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
| **Action** | `export_report` | Writes a self-contained Markdown or HTML decision brief to `data/exports/` (`requires_approval=True`). |
| **Action** | `webhook` | Sends a JSON payload with decision summary to a configured URL (`requires_approval=True`). |

## 5. Harness State Machine & SSE Contract (`src/omni_bi/harness/engine.py`)

### Execution Loop
1. Create `Run` (`status="running"`), emit `run_started`.
2. Build system prompt containing: BI researcher instructions, active dataset names/schemas summary, and OpenAI function schemas for all enabled `Tool` and `Action` plugins.
3. Loop while `steps_used < budget.max_steps` and `tokens_used < budget.max_total_tokens`:
   - Check cooperative cancellation flag; if cancelled, set `status="cancelled"`, emit `run_cancelled`, return.
   - Call `LLMClient.chat(messages, tools)`. Increment `steps_used` and `tokens_used`.
   - If the LLM returns a final text response with no tool calls: persist `final_answer`, set `status="completed"`, emit `run_completed`, return.
   - For each requested tool call:
     - Look up plugin in `PluginRegistry` and validate arguments against `InputSchema`.
     - **HITL Check:** If `plugin.requires_approval` is `True`:
       - Compute `args_digest = sha256(canonical_json(args))`.
       - Persist `ApprovalRequest(status="pending")` and current `messages_json` in `runs`.
       - Set `status="awaiting_approval"`, emit `approval_required`, and exit the loop cleanly.
     - Otherwise emit `tool_call`, execute `plugin.execute(ctx, validated_args)`, persist any returned `ViewSpec` (emitting `view_spec`), append tool result to `messages`, emit `tool_result`.
4. If budget is exhausted before completion, force one final synthesis call without tools (or mark `failed` with `"budget_exceeded"`).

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
| `run_started` | `{thread_id, budget, model, web_search}` | Run accepted; shows the active model and whether public web search is effective. |
| `step_started` | `{step_id, kind, label}` | `kind` ∈ `routing`, `probe`, `llm`, `tool`, `action`, `synthesis`; `label` is a plain-English "doing now" line. |
| `step_completed` | `{step_id, status, summary, details, duration_ms}` | `status` ∈ `ok`, `error`, `skipped`, `cancelled`; `details` is a redacted, expandable `ActivityDetail`. |
| `sources_planned` | `{step_id, intents, candidates}` | Routing result: the detected intents plus every `SourceCandidate` (`kind` ∈ `dataset`, `documents`, `document`, `web`, `mcp`), each with `selected`, `score`, and a human-readable `reason`. Skipped sources say why, e.g. "Skipped: web search is not enabled for this workspace". |
| `tool_call` / `tool_result` | `{step_id, tool, label, details}` / `{step_id, tool, ok, summary, details, citations}` | Tool I/O tied to its step. |
| `thinking` | `{text}` | Short model narration between tool calls. |
| `view_spec` | the full `ViewSpec` | A visual is ready. |
| `decision_created` | `{decision_id, title, confidence, evidence_ids}` | A decision was recorded. |
| `approval_required` / `approval_resolved` | `{approval_id, action, reason, label, details}` / `{approval_id, action, decision, note}` | HITL gate. |
| `run_resumed` | `{approval_id, message}` | Emitted when a paused run continues after a decision. |
| `token_delta` | `{text}` | Reserved for token streaming. |
| `run_completed` / `run_failed` / `run_cancelled` | `{final_answer, citations, unverified_ids, provenance}` / `{error}` / `{reason}` | Terminal events. `unverified_ids` lists any IDs cited in the answer that were never returned by a tool in this run. `provenance` is the answer's `ExecutionProvenance` (§7.3). |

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
  - `Run` adds `steps_used`, `tool_calls_used`, `tokens_used`, `active_ms`, `final_answer`, `error`, and `budget`.
  - `RunBudget` adds `max_tool_calls`.
  - `ApprovalRequest` adds `tool_call_id` and `execution_status` (`not_started`, `running`, `succeeded`, `failed`, `uncertain`) so a crash mid-action is never silently retried.
  - `SearchHit` adds `distance` and `match`.
  - Public payload models: `ActivityDetail`, `StepStartedPayload`, `StepCompletedPayload`, `SourceCandidate`, `SourcesPlannedPayload`, `ToolCallPayload`, `ToolResultPayload`, `WorkspaceSettings`, `WorkspaceStatus`.
  - `PluginContext` is a dataclass.
  - `ToolResult` (in `protocols.py`) carries `ok`, `data`, `citations`, `view_spec`, `decision`, `leads`, `summary`, `details`, `skipped`, and `error`.
- **ID prefixes:** adds `stp_` (step) and `apr_` (approval).
- **SQLite tables:** adds `meta` (schema version) and `workspace_settings`.
- **Store modules:** `sqlite_store.py` is composed from `sqlite_base.py`, `sqlite_knowledge.py`, `sqlite_runs.py`, and `sqlite_approvals.py`. `sql_guard.py` holds the DuckDB read-only validator.
- **Harness modules:** `engine.py` is split into `runner.py` (run lifecycle), `dispatch.py` (tool dispatch and HITL), `prompts.py`, `routing.py`, `intents.py`, and `probes.py`.
- **Settings:** adds `LLM_PROVIDER` (`openai` | `openrouter` | `mock`), `OMNI_MOCK_SCRIPT`, `OMNI_MOCK_DELAY_MS`, `DEFAULT_MAX_TOOL_CALLS`, `ROUTE_SEMANTIC_MAX_DISTANCE`, `WEB_SEARCH_PROVIDER`/`WEB_SEARCH_URL`/`WEB_SEARCH_MAX_RESULTS`, `UPLOAD_MAX_BYTES`, `OMNI_PLUGIN_DIRS`, `MCP_ENABLED`, and `MCP_SERVERS_JSON`. All are listed in `.env.example`.
- **OpenRouter:** `LLM_PROVIDER=openrouter` uses `https://openrouter.ai/api/v1` for chat and embeddings, requires `LLM_API_KEY`, and checks embedding vector lengths against `EMBEDDING_DIM`. `LLM_BASE_URL` remains configurable in `openai` mode.

### 6.4 Plugin additions
- `web_search` (Tool): uses SearXNG and is unavailable unless configured and opted in. Results are leads only; the model must `web_fetch` a page before citing it.
- `extract_entities`: deferred, because v1 has no entity-extraction tool. The `entities` and `edges` tables exist for graph views.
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
| `GET /v1/runs/{id}` | Run status and budget usage. |
| `GET /v1/runs/{id}/events?after=<seq>` | Non-streaming event replay. |
| `GET /v1/runs/{id}/views`, `GET /v1/runs/{id}/approvals` | Artifacts of a run. |
| `GET /v1/approvals` | Pending and resolved approvals. |
| `GET /v1/decisions/{id}` | One decision with its evidence and views. |
| `GET /v1/views/{id}` | One persisted `ViewSpec`. |
| `GET /v1/workspace`, `PUT /v1/workspace/settings` | Model and web-search status; web-search opt-in. |
| `GET /healthz` | Liveness and version (no auth). |

`GET /v1/runs/{id}/stream` also accepts `?after=<seq>`, which is equivalent to `Last-Event-ID`. The web client uses `fetch` streaming rather than `EventSource` so that it can send `X-API-Key`.

## 7. v0.2 Additions (M6–M10)

The v0.2 specification is [v0_2_spec_overview_and_ux.md](v0_2_spec_overview_and_ux.md). This section records what was built and any deviations from it.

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

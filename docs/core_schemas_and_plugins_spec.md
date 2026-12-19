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

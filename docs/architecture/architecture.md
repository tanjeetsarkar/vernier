# ARCHITECTURE.md — Omni-BI (Vernier) System Architecture

> **Current v2.1 Architecture:** This document preserves the original v1 behavioral loop and evolution path. For the **as-built distributed v2.0 / v2.1 architecture** (PostgreSQL 17 + `pgvector`, Redis Streams/Pub/Sub, S3/MinIO, standalone `vernier-harness`, zero-secret `vernier-sandbox`, Core LLM Gateway `POST /internal/v1/llm/chat`, 5-layer grounded prompts, `<untrusted_data>` quarantine, Settings workspace, and migration `0012` / `SCHEMA_VERSION = 14`), see [v2_architecture.md](v2_architecture.md).

## 1. Architectural Vision

`omni-bi` is a **local-first, modular Hybrid Business Intelligence platform**. It unifies:
- **Unstructured Intelligence** (news feeds, web pages, articles, notes) from `omni-g`'s vision.
- **Structured Analytics** (CSV, Parquet, JSON, SQL datasets) required for quantitative BI.
- **Agentic Research** (tool calling, streaming, active safety timeout, human-in-the-loop approvals) distilled from `haas`.

The core architectural thesis is **modularity through clean Python protocols, not through premature distributed infrastructure**. Every component runs inside a single Python process on Day 1, while preserving clean seam boundaries so storage, queues, and auth can scale independently when real usage demands it.

## 2. The 5-Stage Hybrid BI Behavioral Loop

Every feature in `omni-bi` maps to one of five core Business Intelligence behaviors:

```mermaid
flowchart TB
    subgraph S1["Stage 1: Ingest & Normalize"]
        I1["RSS / News Plugin"] --> N["Canonical Normalizer<br/>(SHA-256 Dedup + Provenance)"]
        I2["Web URL Plugin"] --> N
        I3["CSV / Parquet Plugin"] --> N
    end

    subgraph S2["Stage 2: Sense-Make & Model"]
        N -->|"Unstructured"| DB1["SQLite / Postgres Store<br/>(Docs + FTS + Vector + Ontology)"]
        N -->|"Structured"| DB2["DuckDB Engine<br/>(:memory: over Silver Parquet)"]
        N -->|"Raw Artifacts"| FS["Blob Store<br/>(S3 / MinIO or data/blobs/)"]
    end

    subgraph S3["Stage 3: Investigate & Research (Simplified Harness)"]
        Q["User Question / Thread"] --> H["Async Harness Loop<br/>(Active Safety Timeout)"]
        H <-->|"Tool Calls"| T["Tools: duckdb_sql, doc_search,<br/>web_fetch, extract_entities"]
        T <--> DB1
        T <--> DB2
        H <-->|"OpenAI-Compatible API"| LLM["Ollama / Cloud LLM"]
    end

    subgraph S4["Stage 4: Synthesize & Visualize"]
        H -->|"ViewSpec JSON"| V["Visualizers<br/>(Chart, Table, Graph, Brief)"]
        V -->|"SSE Stream"| UI["Thin Web Workbench<br/>(Chat + Data + Viz Canvas)"]
    end

    subgraph S5["Stage 5: Decide & Act"]
        H -->|"Decision Record"| DEC["Auditable Decision<br/>(Options, Evidence, Confidence)"]
        DEC -->|"Action Plugin"| GATE["HITL Approval Gate"]
        GATE -->|"Approved"| ACT["Webhook / Export / Monitor"]
    end
```

### Behavioral Responsibilities
1. **Ingest & Normalize:** Converts any external source into either a `Document` (unstructured text + metadata) or a `Dataset` (structured table registered in DuckDB). Computes a SHA-256 `content_hash` to guarantee idempotent ingestion.
2. **Sense-Make & Model:** Indexes documents in FTS (`documents_fts` / GIN `tsvector`) and vectors (`sqlite-vec` / `pgvector`), extracts typed `ontology_nodes`/`ontology_edges`, and profiles `Dataset` schemas (column types, row counts, null rates, min/max/sample values) so the LLM understands the data before writing SQL. *(Legacy v0.1 `entities`/`edges` tables were dropped in migration `0012`, `SCHEMA_VERSION = 14`.)*
3. **Investigate & Research:** Runs an iterative, bounded `asyncio` tool-calling loop (`Harness`). The agent plans queries, joins insights across structured DuckDB tables and unstructured SQLite documents, fetches live web data when local context is stale, and cites exact source IDs.
4. **Synthesize & Visualize:** Emits declarative `ViewSpec` objects (ECharts config, data table, entity graph, or Markdown decision brief) attached to the run. The frontend renders specs dynamically without hardcoding domain-specific dashboards.
5. **Decide & Act:** Captures a structured `Decision` record linked to supporting evidence (`Document` IDs, SQL query snapshots, `ViewSpec` IDs). Any side-effecting `Action` plugin pauses at an explicit Human-in-the-Loop (HITL) approval gate before executing.

## 3. System Components & Boundaries

### 3.1 Core Layer (`src/omni_bi/`)
- **`models.py`**: Single source of truth for all Pydantic v2 domain schemas.
- **`config.py`**: Environment-driven settings via `pydantic-settings` (`.env` support for LLM base URL, API key, model names, data directory, run safety timeout).
- **`store/base.py`**: Abstract `MetadataStore` and `AnalyticsStore` protocols. No component outside `store/` may issue raw SQLite or DuckDB driver calls.

### 3.2 Embedded Storage Layer (`src/omni_bi/store/`)
- **`sqlite_store.py` (`data/omni.db`, offline test adapter; default runtime is `PostgresStore`)**:
  - Transactional state: `threads`, `runs`, `run_events`, `approvals`, `decisions`, `view_specs` (`runs` and `view_specs` carry `provenance_json` since v0.2).
  - Workspace knowledge (v0.2): `semantic_entries` (glossary terms, metrics, endorsed queries) and `source_digests` (one auto-digest per dataset or document).
  - Knowledge store: `documents` (with `content_hash` unique constraint), `documents_fts` (FTS5 virtual table), `document_chunks_vec` (`sqlite-vec` embeddings; PG uses `document_chunks`), and typed `ontology_nodes`/`ontology_edges` (legacy v0.1 `entities`/`edges` were dropped in migration `0012`).
  - Configured with `WAL` journal mode, foreign keys enabled, and busy timeout.
- **`duckdb_store.py` (ephemeral `:memory:` over Silver Parquet)**:
  - Queries immutable Bronze→Silver Parquet snapshots stored in S3/MinIO (with local read-through cache) or `data/silver/`.
  - Generates automatic `DatasetProfile` summaries (columns, types, row count, sample rows) stored in metadata.
  - Executes LLM-generated analytical SQL in strict `:memory:` read-only mode (`allowed_paths`, `enable_external_access=false`, `lock_configuration=true`) with AST validation (`sql_guard.py`), timeout, and row limits.
- **Blob Store (`data/blobs/`)**:
  - Stores raw downloaded files (original CSV/Parquet, raw HTML snapshots, exported reports) addressed by SHA-256 hash.

### 3.3 Simplified Harness (`src/omni_bi/harness/`)
Distilled from `haas` into three focused modules:
- **`llm.py`**: Thin wrapper over the `openai` Python SDK (`AsyncOpenAI`), supporting Ollama (`http://localhost:11434/v1`) and any OpenAI-compatible cloud provider via config. Supports chat completions with tool calling and embeddings.
- **`events.py`**: In-process `EventBus` that persists every `RunEvent` to SQLite (with monotonic `seq` numbers) and fans out live events to SSE subscribers. Supports gapless replay via `Last-Event-ID`.
- **`engine.py`**: The bounded `HarnessEngine`:
  - Loads thread history and enabled tool definitions from `PluginRegistry`.
  - Executes the loop: `LLM call -> tool dispatch -> event emit` until final answer, approval pause, cancellation, or timeout.
  - Enforces per-run active safety timeout `DEFAULT_TIMEOUT_SECONDS` (default 180s) while recording `steps_used`, `tokens_used`, `tool_calls_used`, and `active_ms` as read-only telemetry.
  - Implements **HITL Pause/Resume**: when a tool or action has `requires_approval=True`, the engine persists an `ApprovalRequest`, sets run status to `awaiting_approval`, emits an `approval_required` SSE event, and exits cleanly. When the user approves via API, the engine resumes execution from the persisted state.

### 3.4 Plugin System (`src/omni_bi/plugins/`)
Five Python `Protocol` interfaces auto-discovered by `PluginRegistry`:
- **`Ingestor`**: External source -> `Document` / `Dataset`.
- **`Tool`**: Callable by the LLM during a `Run` -> structured JSON + optional citations.
- **`Visualizer`**: Data/analysis payload -> declarative `ViewSpec`.
- **`Action`**: Side-effecting real-world operation -> `ActionResult` (HITL-gated by default).
- **`Transform`**: User-invoked evidence retrieval for one typed entity. The project job manager queues it independently of the LLM harness, persists progress, and validates the evidence before linking it.
- **Optional MCP Bridge (`mcp_adapter.py`)**: Wraps external Model Context Protocol (MCP) servers as standard `Tool` plugins so existing `omni-g` MCP plugins remain usable without requiring MCP for native plugins.

### 3.5 API & Thin Frontend (`api/` + `web/`)
- **FastAPI (`api/`)**: Exposes versioned REST endpoints (`/v1/*`) and Server-Sent Events (`/v1/runs/{run_id}/stream`). In production/local single-binary mode, FastAPI serves the built `web/dist` static bundle directly on one port (`http://localhost:8000`).
- **Web Workbench (`web/`)**: Vite + React + TypeScript app with five ways to explore a project:
  1. **Sources & Datasets:** Upload CSV/Parquet, add URLs/RSS feeds, inspect schema profiles, and maintain the Glossary & Metrics (semantic layer).
  2. **Research Thread:** The auto-digest home with starter chips, then a chat interface with live collapsible tool-call trace (from SSE), inline HITL Approve/Reject cards, and cited answers with the trust drawer.
  3. **Visual Canvas:** Dynamic renderer for the nine `ViewSpec` kinds (ECharts, TanStack Table, React Flow, card lists, ego explorer, anomaly cards, comparison matrices, KPI strips, Markdown Briefs).
  4. **Decisions Log:** Auditable history of decisions, linked evidence, and executed actions.
  5. **Investigation Board:** Project-scoped evidence graph with ELK layout in a worker, persistent pins, and a phone-first ego explorer.

  Below 768px the panels become tabs in a bottom navigation bar, and each view kind switches to a phone layout (§3.8).

### 3.6 Source Routing — Knowing Where to Look (as built)
Before the model's first call, each run plans its sources (`harness/routing.py`):
1. **Intent detection** (`harness/intents.py`): the question is classified into intents and key terms. For example, "why did revenue dip" maps to `quantitative` + `explanatory`, "latest news" maps to `external`, and "recommend" maps to `decision`.
2. **Cheap probes** (`harness/probes.py`):
   - Dataset schemas, sample values, and a row-count value probe.
   - A hybrid document search, where semantic-only hits must fall below a distance threshold.
   - Web-search availability under the workspace policy.
   - Any registered MCP tools.
3. **Plan:** each candidate gets a score, a `selected` flag, and a plain-English reason. Sources not selected say why, e.g. "Skipped: web search is not enabled for this workspace". The plan is streamed as `sources_planned` and injected into the system prompt, so the model starts with the right tools. It can still call any enabled tool.

### 3.7 Live Activity Timeline (as built)
All work runs as **steps** (`step_started` → `tool_call`/`tool_result` → `step_completed`). Each step carries a kind (`routing`, `probe`, `llm`, `tool`, `action`, `synthesis`), a plain-English label, an outcome summary, a duration, and redacted, expandable details. The web workbench reduces the event stream (`web/src/lib/timeline.ts`) into:
- a "Now:" banner;
- a step timeline with the source plan;
- inline approval cards;
- the cited final answer, which flags any unverified IDs.

A contract test (`tests/integration/test_web_contract.py`) keeps the backend's event shapes in sync with the fixture that the UI's reducer tests use.

### 3.8 v0.2 Additions (as built)
v0.2 keeps the same storage, harness and plugin boundaries; it adds no new services, and its only new runtime dependency is `pyyaml`. Full details are in `core_schemas_and_plugins_spec.md` §7.
- **Semantic layer** (`semantic.py`, `semantic_entries`): business terms, metrics with their SQL, and endorsed queries. Matching entries are injected into the system prompt in a stability order (stable workspace context first, per-run material last), and the `lookup_semantic` tool lets the model fetch a definition. A completed run's SQL can be endorsed from the answer.
- **Auto-digest & starter chips** (`digest.py`, `source_digests`): every ingested dataset or document gets a deterministic summary, a KPI headline view and suggested starter questions (`starters.py`, optionally polished by the model), so an empty thread opens with something useful before the first question.
- **Provenance & trust** (`harness/provenance.py`): tool results, never model text, are collected into an `ExecutionProvenance` on the run and on each view: the SQL that ran, coverage, filters, numbered passages and uncertainty flags. The client renders it as citation popovers, a freshness strip and the "How was this calculated?" trust drawer.
- **Mobile-first view kinds** (`view_models.py`): `card_list`, `ego_explorer`, `anomaly_card` and `comparison_matrix` join `chart`, `table`, `graph`, `brief` and `kpi_strip`. Each has a responsive client layout; graphs open as an ego explorer on phones.

### 3.9 v0.3 Projects, Investigation and Learning

Projects own threads, runs, decisions, and semantic definitions. A project links to canonical evidence by reference, so shared sources use one blob, SQLite record, and (for datasets) DuckDB table. The run's project scopes source planning, retrieval, and SQL at the storage boundary. Existing API calls still use `prj_default` when no project is supplied. See [the v0.3 roadmap](../archive/v0_3_implementation_roadmap.md) and `core_schemas_and_plugins_spec.md` §8.1.

- **Acquisition:** One outbound policy checks public addresses and redirects, robots rules, and bounded per-domain rate limits. The HTTP cache revalidates responses; it is not an evidence index. Browser rendering is opt-in and is never a fallback for a publisher block. User-supplied clips resolve blocked records with local extraction and both provenance hashes.
- **Investigation:** Canonical entities are linked into a project graph. Statements retain their snapshots; identity judgements are reversible, with contested evidence computed at read time. Transform jobs are user-invoked, bounded, cached by normalized input and project, and replayable over SSE. They are not advertised as callable LLM tools.
- **Learning:** An in-process reflector observes typed execution events and explicit user signals. SQLite retains versioned before/after states for rollback. Source reliability ranks recommendations without changing the outbound policy. Proposed judgment rules cannot reach prompts until approved; global promotion shares only the approved rule with opted-in projects. Active playbooks start ordinary bounded runs instead of replaying stored tool arguments.

### 3.10 Acquisition and investigative evidence

Public pages and feeds pass through one public-egress, robots, throttling, and conditional-cache pipeline. A blocked response yields a project record and raw hash, not a searchable document. A user may attach a local clip instead. The investigation layer combines immutable blob references, atomic statements and relationships with separate project-local layout. Resolver judgements link existing identities reversibly; a conflicting observation stays visible rather than replacing prior evidence. Transform jobs use the same Python process, SQLite replay, and separate concurrency limits; they never become LLM tool calls.

## 4. API Surface Summary

| Method & Path | Purpose |
| :--- | :--- |
| `POST /v1/ingest` | Run an `Ingestor` plugin (URL, RSS feed, or file upload) and persist normalized data |
| `GET /v1/documents` | List or search ingested documents (hybrid FTS5 + vector query) |
| `GET /v1/datasets` | List registered DuckDB datasets and their profiled schemas |
| `POST /v1/threads` | Create a new research thread |
| `POST /v1/threads/{id}/runs` | Start a bounded harness run on a thread |
| `GET /v1/runs/{id}/stream` | SSE stream of typed `RunEvent`s (supports `Last-Event-ID` replay) |
| `POST /v1/runs/{id}/cancel` | Cooperatively cancel an active run |
| `POST /v1/approvals/{id}/decide` | Approve or reject a paused HITL action and resume the run |
| `GET /v1/decisions` | List saved `Decision` records with linked `ViewSpec`s and sources |
| `GET /v1/plugins` | List discovered plugins, schemas, and enabled/disabled status |
| `GET /v1/workspace`, `PUT /v1/workspace/settings` | Model and web-search status; opt in to public web search |
| `GET /v1/semantic`, `POST /v1/semantic`, `PATCH`/`DELETE /v1/semantic/{id}` | Manage glossary terms, metrics and endorsed queries (v0.2) |
| `POST /v1/runs/{id}/endorse` | Save a completed run's SQL as an endorsed query (v0.2) |
| `GET /v1/workspace/starter-state`, `GET /v1/sources/{source_id}/digest` | Auto-digests and starter chips (v0.2) |

The full as-built endpoint list is in `core_schemas_and_plugins_spec.md` §6.5. The interactive OpenAPI docs are at `/docs` on a running server.

## 5. Security & Reliability Model (v1)

- **Read-Only Analytical SQL:** `duckdb_sql` parses/validates SQL and runs against a read-only connection so prompt injection in scraped web pages cannot mutate or drop datasets.
- **Prompt Injection Boundary:** Scraped web/news text returned by `doc_search` or `web_fetch` is wrapped in explicit data delimiters and never concatenated into system instructions.
- **No Unapproved Side Effects:** `Action` plugins cannot execute without an approved `ApprovalRequest` record bound to a SHA-256 digest of the exact action arguments.
- **Deterministic Replay:** Every run event, tool input/output, and SQL query is stored in SQLite, making any BI conclusion fully auditable and reproducible.

## 6. Evolution & Scaling Path

| Stage | Trigger to Advance | What Changes (Interfaces Stay Identical) |
| :--- | :--- | :--- |
| **Stage 1: Local Base (v1)** | Default starting state | Single Python process, SQLite (`FTS5` + `sqlite-vec`), DuckDB, local `data/blobs/`, in-process `asyncio` harness. |
| **Stage 2: Scheduled & Heavy Ingest (v2)** | Automated background crawlers, 100+ RSS/web monitors, or slow LLM batch extraction | Add lightweight worker queue (`TaskIQ` or `Huey`) for `Ingestor` jobs and scheduled `Monitor` rules. Interactive harness stays fast in FastAPI. |
| **Stage 3: Distributed Cloud-Native (v2.0 / v2.1 — current default)** | Implemented in Compose & Helm | `PostgresStore` (PostgreSQL 17 + `pgvector`), `S3BlobStore` (MinIO/S3), `RedisEventBus` (Streams + Pub/Sub), standalone `vernier-harness` (7 pillars + Core LLM Gateway), zero-secret `vernier-sandbox`, `auth` (local/forward_auth/OIDC), RBAC, and DB-backed `SettingsWorkspace`. Offline single-node SQLite/local/memory adapters remain for fast unit tests. |

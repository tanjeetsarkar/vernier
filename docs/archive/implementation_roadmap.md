# IMPLEMENTATION_ROADMAP.md — Agent-Executable Milestone Plan

Execute these milestones strictly in order. Do not begin the next milestone until all acceptance criteria and automated tests for the current milestone pass (`uv run ruff check . && uv run pyright && uv run pytest`).

## Status (as built)

| Milestone | Status | Verified by |
| :--- | :--- | :--- |
| M0 Skeleton & config | Done | `tests/unit/test_models.py`, `tests/unit/test_cli.py` |
| M1 Embedded storage | Done | `tests/unit/test_sqlite_store.py`, `test_duckdb_store.py`, `test_blob_store.py` |
| M2 Plugins | Done | `tests/unit/test_plugins.py`, `test_registry.py`, `test_egress.py` |
| M3 Harness + API + SSE | Done | `tests/integration/test_runs_api.py`, `tests/unit/test_routing.py` |
| M4 Web workbench | Done | `web`: `npm run lint && npm test && npm run build`, `npm run e2e` (Playwright, mock LLM) |
| M5 Hybrid scenario + MCP | Done | `tests/integration/test_hybrid_bi_scenario.py`, `tests/unit/test_mcp_adapter.py`, `uv run pytest -m live` (Ollama) |

The documentation itself is checked by `tests/unit/test_docs.py`, which verifies that links resolve and that every event type, setting, and route is documented. The [user guide](../guides/user_guide.md) and [developer guide](../guides/developer_guide.md) are held in sync with the code by the same tests (settings, plugins, CLI, step vocabulary, module map, npm scripts, screenshots, runnable examples) and by `.githooks/commit-msg`; screenshots are regenerated with `cd web && npm run screenshots`. Contract changes made during implementation are recorded in `core_schemas_and_plugins_spec.md` §6.

These milestones shipped as v0.1.0. The v0.2 milestones (M6–M10: semantic layer, auto-digest, provenance and trust drawer, mobile-first view kinds, end-to-end verification) continue in [v0_2_implementation_roadmap.md](v0_2_implementation_roadmap.md); their contract changes are in `core_schemas_and_plugins_spec.md` §7.

V0.3.0 implements the [v0.3 roadmap](v0_3_implementation_roadmap.md) (M11–M16): projects, compliant acquisition and manual clips, evidence transforms, the desktop/mobile Investigation Board, and audited learning. See the [as-built contracts](../architecture/core_schemas_and_plugins_spec.md#8-v03-additions) and the [offline release verification](../architecture/core_schemas_and_plugins_spec.md#86-end-to-end-v03-verification-m16).

## Milestone 0: Project Skeleton & Config Foundation

**Goal:** Bootable Python package, configuration loader, and test harness with zero external dependencies.

**Files to create:**
- `pyproject.toml` (Python `>=3.12`, dependencies: `fastapi`, `uvicorn[standard]`, `pydantic>=2.10`, `pydantic-settings`, `duckdb`, `sqlite-vec`, `openai`, `httpx`, `feedparser`, `trafilatura`, `typer`; dev: `pytest`, `pytest-asyncio`, `ruff`, `pyright`).
- `src/omni_bi/config.py` (`Settings` class reading `OMNI_DATA_DIR`, `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL`, `EMBEDDING_MODEL`, `EMBEDDING_DIM`).
- `src/omni_bi/models.py` (all canonical Pydantic v2 models from `CORE_SCHEMAS_AND_PLUGINS_SPEC.md`).
- `src/omni_bi/cli.py` (`omni-bi serve`, `omni-bi version`).
- `.env.example` and `.gitignore` (ignoring `data/`).

**Acceptance Criteria:**
- `uv sync` succeeds cleanly.
- `uv run omni-bi version` exits 0.
- Unit tests validate serialization/deserialization of all canonical models.

## Milestone 1: Embedded Storage Layer (SQLite + DuckDB)

**Goal:** Persist documents, hybrid search, entities/edges, analytical datasets, and run state using only local embedded files.

**Files to create:**
- `src/omni_bi/store/base.py` (`MetadataStore` and `AnalyticsStore` protocols).
- `src/omni_bi/store/sqlite_store.py` (schema init, CRUD for documents/datasets/threads/runs/events/views/decisions/approvals, FTS5 + `sqlite-vec` hybrid search with RRF).
- `src/omni_bi/store/duckdb_store.py` (CSV/Parquet/JSON registration, `SUMMARIZE` profiling, read-only SQL guardrails).
- `src/omni_bi/store/blob_store.py` (content-addressed `data/blobs/<sha256>`).

**Acceptance Criteria:**
- Ingesting the same document twice increments `skipped_duplicates` without inserting a duplicate row.
- Hybrid search returns relevant results when querying by exact keyword (FTS5) or semantic vector (`sqlite-vec`).
- `duckdb_sql` executes `SELECT` aggregations over a fixture CSV and raises a security error on `DROP TABLE` or `COPY ... TO`.

## Milestone 2: Plugin Registry & Starter Ingestors/Tools

**Goal:** Modular 4-protocol plugin registry with working data ingestion and research tools.

**Files to create:**
- `src/omni_bi/plugins/protocols.py`
- `src/omni_bi/plugins/registry.py` (auto-discovery + OpenAI tool schema generator).
- `src/omni_bi/plugins/ingestors/web_url.py`
- `src/omni_bi/plugins/ingestors/rss_news.py`
- `src/omni_bi/plugins/ingestors/local_dataset.py`
- `src/omni_bi/plugins/tools/list_sources.py`
- `src/omni_bi/plugins/tools/duckdb_sql.py`
- `src/omni_bi/plugins/tools/doc_search.py`
- `src/omni_bi/plugins/tools/web_fetch.py`
- `src/omni_bi/plugins/visualizers/` (`chart_spec.py`, `table_spec.py`, `graph_spec.py`, `brief_spec.py`).
- `src/omni_bi/plugins/tools/create_view.py` and `record_decision.py`.
- `src/omni_bi/plugins/actions/export_report.py` and `webhook.py`.

**Acceptance Criteria:**
- Adding a new plugin file implementing `Tool` makes it automatically discoverable without editing core engine code.
- `web_url` blocks SSRF targets (`127.0.0.1`, `169.254.169.254`, private RFC1918 ranges).
- `export_report` and `webhook` declare `requires_approval = True`.

## Milestone 3: Simplified Harness Engine & FastAPI + SSE Layer

**Goal:** Bounded async LLM research loop with streaming events and HITL pause/resume.

**Files to create:**
- `src/omni_bi/harness/llm.py` (`AsyncOpenAI` wrapper + deterministic `MockLLMClient` for offline tests).
- `src/omni_bi/harness/events.py` (`EventBus` + SQLite persistence + `Last-Event-ID` replay).
- `src/omni_bi/harness/engine.py` (`HarnessEngine` loop, budget enforcement, cancellation, HITL pause/resume).
- `src/omni_bi/api/app.py` and `src/omni_bi/api/routes/` (`ingest.py`, `datasets.py`, `threads.py`, `runs.py`, `approvals.py`, `decisions.py`, `plugins.py`).

**Acceptance Criteria:**
- Integration test with `MockLLMClient` verifies a full multi-step run: `list_sources` -> `duckdb_sql` -> `doc_search` -> `create_view` -> `record_decision` -> `export_report` (pauses with `awaiting_approval`).
- Reconnecting to `/v1/runs/{id}/stream` with `Last-Event-ID: 2` replays events starting at `seq=3` with zero gaps.
- Calling `POST /v1/approvals/{id}/decide` with `approved` executes `export_report` and completes the run; `rejected` informs the LLM without executing the action.
- Exceeding `max_steps` stops the run deterministically without hanging.

## Milestone 4: Thin Web Workbench (`web/`)

**Goal:** Clean, responsive single-page BI workspace that renders any `ViewSpec` and streams live harness runs.

**Files to create:**
- `web/` initialized with Vite + React + TypeScript + Tailwind CSS.
- Components:
  - `SourcesPanel.tsx` (upload CSV/Parquet, paste URL/RSS feed, view dataset column profiles).
  - `ThreadChat.tsx` (prompt input, SSE event stream viewer with collapsible tool calls, inline HITL Approve/Reject card).
  - `ViewCanvas.tsx` (dynamic dispatcher rendering `chart` via ECharts, `table` via TanStack Table, `graph` via React Flow, `brief` via Markdown renderer with clickable source badges).
  - `DecisionsLog.tsx` (filterable list of recorded decisions with linked evidence and confidence badges).

**Acceptance Criteria:**
- `npm run build` outputs to `web/dist`, served directly by `uv run omni-bi serve` on `http://localhost:8000`.
- End-to-end manual/Playwright test confirms uploading a CSV, running a question, seeing live SSE tool steps, viewing a rendered ECharts bar/line chart, and approving an export action.

## Milestone 5: Reference End-to-End BI Scenario & Optional MCP Bridge

**Goal:** Prove the full Hybrid BI loop on a realistic mixed-data decision problem and enable backward compatibility with `omni-g` MCP tools.

**Deliverables:**
- `tests/fixtures/sample_sales.csv` + `tests/fixtures/sample_news.xml` (local RSS fixture).
- `tests/integration/test_hybrid_bi_scenario.py`:
  1. Ingests `sample_sales.csv` into DuckDB and `sample_news.xml` into SQLite.
  2. Prompts the harness: *"Why did Q3 revenue dip in the Northeast region, visualize the monthly trend, and recommend whether to shift supplier allocation?"*
  3. Verifies the agent queries both DuckDB and SQLite, emits a `ChartViewSpec`, records a `Decision` citing both the dataset and news document IDs, and pauses for HITL approval before exporting the brief.
- `src/omni_bi/plugins/mcp_adapter.py`: Optional adapter wrapping an external MCP server's tools as `omni-bi` `Tool` plugins.

**Acceptance Criteria:**
- Full hybrid scenario passes deterministically in CI using `MockLLMClient` and runs live against local Ollama (`qwen2.5:3b` + `nomic-embed-text`) or a configured cloud OpenAI-compatible model.

# AGENTS.md — Omni-BI Coding Agent Operating Manual

This repository (`omni-bi`) is a simplified, modular, local-first **Hybrid Business Intelligence** application. It merges the data-to-insight mission of `omni-g` with the bounded LLM harness of `haas`, stripping away premature enterprise infrastructure so a single developer or small team can ingest any data (news, websites, CSV/Parquet datasets, APIs), investigate it with an LLM harness, generate dynamic visualizations, and reach auditable real-world decisions.

Read the companion specification documents in order before writing code:
1. [docs/architecture.md](docs/architecture.md) — System boundaries, 5-stage BI loop, storage, API, and scaling stages.
2. [docs/technical_glossary_and_decisions.md](docs/technical_glossary_and_decisions.md) — Every technical concept defined in Current Proposed State (v1) vs. Future State (v2/v3) with explicit upgrade triggers.
3. [docs/core_schemas_and_plugins_spec.md](docs/core_schemas_and_plugins_spec.md) — Exact Pydantic v2 models, SQLite DDL, DuckDB conventions, the 4 Plugin Protocols, and the Harness/SSE contract.
4. [docs/implementation_roadmap.md](docs/implementation_roadmap.md) — Phased milestones (M0–M5), file targets, and acceptance tests.

## Non-Negotiable Simplicity Guardrails (v1)

Coding agents MUST NOT introduce enterprise infrastructure that violates v1 scope. Specifically:
- **Zero required Docker containers for local development.** The entire backend must run via `uv run omni-bi serve` using embedded SQLite, embedded DuckDB, and local filesystem storage.
- **Single backend language (Python 3.12+).** Do not add Go, Rust, or separate Node backend services.
- **No external message brokers or graph/vector servers in v1.** Do not add Kafka, Redis, Celery, Flower, Neo4j, Qdrant, MinIO, PostgreSQL, or OpenTelemetry unless explicitly executing a Future State (v2/v3) migration task.
- **No multi-tenant auth or RBAC in v1.** v1 is single-workspace, local-first. Keep interfaces clean so tenant/user context can be injected later, but do not implement OIDC, JWT RBAC, or PostgreSQL RLS.
- **Interface-first modularity.** Core modules (`harness/`, `api/`, `plugins/`) MUST talk to abstract `Store` and `LLMClient` protocols—never import `sqlite3` or `duckdb` directly inside plugins or routes.

## Repository Layout

```text
omni-bi/
├── agents.md / readme.md
├── pyproject.toml / .env.example
├── docs/                       # architecture, glossary, core spec (§6 = as-built), roadmap (with status)
├── src/omni_bi/
│   ├── cli.py                  # serve, ingest, plugins, schema, version
│   ├── config.py               # pydantic-settings (every option in .env.example)
│   ├── models.py               # Canonical Pydantic v2 models + event payloads
│   ├── services.py             # Composition root (stores, LLM, registry)
│   ├── knowledge.py            # Normalize, chunk, embed, persist documents
│   ├── redact.py               # Redaction for the activity stream and logs
│   ├── net/                    # SSRF-safe fetching, web search + query minimization
│   ├── store/                  # base protocols, sqlite_* mixins, duckdb_store, sql_guard, blob_store
│   ├── harness/
│   │   ├── llm.py              # OpenAI-compatible + scripted mock client
│   │   ├── events.py           # Persisted RunEvent bus, SSE serializer
│   │   ├── engine.py / runner.py / dispatch.py / prompts.py   # bounded loop, HITL
│   │   └── routing.py / intents.py / probes.py                # where to look, and why
│   ├── plugins/
│   │   ├── protocols.py, registry.py, mcp_adapter.py
│   │   ├── ingestors/          # web_url, rss_news, local_dataset
│   │   ├── tools/              # list_sources, duckdb_sql, doc_search, web_fetch, web_search, create_view, record_decision
│   │   ├── visualizers/        # chart_spec, table_spec, graph_spec, brief_spec
│   │   └── actions/            # export_report, webhook
│   └── api/                    # app.py, deps.py, routes/ (ingest, documents, datasets, threads, runs, approvals, decisions, plugins, workspace)
├── web/                        # Vite + React + TS + Tailwind; src/lib/timeline.ts reduces the event stream; e2e/ Playwright
├── data/                       # Gitignored runtime dir (omni.db, analytics.duckdb, blobs/, exports/)
└── tests/                      # unit/, integration/ (incl. web contract, live), fixtures/
```

## Engineering & Code Quality Standards

### Python Backend
- **Toolchain:** `uv` for dependency management, `ruff` for linting/formatting, `pyright` (standard/strict mode) for static type checking, `pytest` + `pytest-asyncio` for tests.
- **Typing:** All functions, methods, and plugin signatures must be fully type-annotated. Use `pydantic.BaseModel` (v2) with `ConfigDict(extra="forbid")` for external API/plugin payloads.
- **Async discipline:** API routes and the harness loop are `async`. Wrap blocking SQLite/DuckDB/file I/O in `asyncio.to_thread` or use `aiosqlite` so SSE streams never stall.
- **Safety defaults:**
  - `duckdb_sql` tool MUST execute in read-only mode (rejecting `INSERT`, `UPDATE`, `DELETE`, `DROP`, `COPY`, `ATTACH`, `INSTALL`, `LOAD`) and enforce a row limit (default 500) and timeout.
  - All `Action` plugins MUST default to `requires_approval = True` so the harness pauses and waits for explicit user confirmation via the HITL approval endpoint.
  - Every `Document`, `Entity`, `Claim`, and `Decision` MUST preserve source provenance (`source_uri`, `ingested_at`, `content_hash`).

### Frontend (`web/`)
- **Stack:** Vite + React 19 + TypeScript (strict) + Tailwind CSS + ECharts (charts) + React Flow (entity graphs) + TanStack Table (data grids).
- **Thin client rule:** The frontend renders `ViewSpec` JSON payloads emitted by the backend and subscribes to SSE streams (`/v1/runs/{run_id}/stream`). Do not put LLM orchestration, SQL generation, or business logic in frontend code.

## Agent Execution Protocol

When assigned a milestone or task:
1. **Check the spec first.** Verify model names, table columns, and API routes against `core_schemas_and_plugins_spec.md`. Do not invent new field names without updating the spec.
2. **Build vertically per milestone.** Complete one milestone in `implementation_roadmap.md` at a time, including its unit and integration tests, before starting the next.
3. **Keep modules small and replaceable.** Target `< 300` lines per file. If a module grows beyond 400 lines, split along domain boundaries.
4. **Verify before reporting done.** Run the verification suite after every change:
   ```bash
   uv run ruff check .
   uv run pyright
   uv run pytest
   (cd web && npm run lint && npm test && npm run build)   # when web/ changes
   ```
5. **Document deviations.** If a technical decision deviates from `technical_glossary_and_decisions.md`, record the reason and update the document in the same commit.

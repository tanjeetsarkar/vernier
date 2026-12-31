# Omni-BI Developer Guide

This is the hands-on guide for working on Omni-BI: setting up, understanding how a question flows through the system, extending it with plugins, changing the UI, testing, and keeping the documentation true.

It complements the reference documents:
- [architecture.md](../architecture/architecture.md): boundaries, the 5-stage loop and the scaling path.
- [core_schemas_and_plugins_spec.md](../architecture/core_schemas_and_plugins_spec.md): the exact contracts. §6 is as-built.
- [technical_glossary_and_decisions.md](../architecture/technical_glossary_and_decisions.md): v1 decisions and their upgrade triggers.
- [implementation_roadmap.md](../archive/implementation_roadmap.md): milestones and status.
- [user_guide.md](user_guide.md): end-user behaviour. Update it together with this guide.
- [cli_guide.md](cli_guide.md): unified `vernier` / `omni-bi` operations CLI (`compose`, `k8s`, `cloud`).
- [agents.md](../../agents.md): guardrails for coding agents.

## Contents
1. [Development setup](#1-development-setup)
2. [Codebase map](#2-codebase-map)
3. [How a question flows through the system](#3-how-a-question-flows-through-the-system)
4. [Source routing internals](#4-source-routing-internals)
5. [The harness: timeout, HITL, recovery](#5-the-harness-timeout-hitl-recovery)
6. [Events and the activity timeline](#6-events-and-the-activity-timeline)
7. [Writing plugins](#7-writing-plugins)
8. [The MCP bridge](#8-the-mcp-bridge)
9. [Storage layer](#9-storage-layer)
10. [The web workbench](#10-the-web-workbench)
11. [HTTP API walkthrough](#11-http-api-walkthrough)
12. [Testing strategy](#12-testing-strategy)
13. [Configuration for developers](#13-configuration-for-developers)
14. [Keeping the guides in sync](#14-keeping-the-guides-in-sync)
15. [Definition of done](#15-definition-of-done)
16. [Troubleshooting for developers](#16-troubleshooting-for-developers)
17. [v1.1 Intelligence Layer & service integrations](#17-v11-intelligence-layer--service-integrations)

---

## 1. Development setup

```bash
uv sync                                    # Python 3.12+ venv with dev tools (ruff, pyright, pytest)
(cd web && npm install)                    # Node 20+
(cd web && npx playwright install chromium)  # only for e2e and screenshots
git config core.hooksPath .githooks        # enables the guide-sync commit check (§14)
cp .env.example .env
```

Typical inner loop, using two terminals:

```bash
# terminal 1: backend (mock model, fast demo pacing)
LLM_PROVIDER=mock OMNI_MOCK_SCRIPT=tests/fixtures/mock_script_northeast.json OMNI_MOCK_DELAY_MS=300 \
  uv run omni-bi serve
# terminal 2: UI with hot reload on http://localhost:5173 (proxies /v1 to :8000)
cd web && npm run dev
```

Use a real model by dropping `LLM_PROVIDER=mock` and running Ollama (`ollama pull qwen2.5:3b nomic-embed-text`).
For hosted models, follow the [OpenRouter setup](user_guide.md#use-openrouter) instead.

### Docker & container workflow (default v2.0 runtime)

Vernier runs via **Docker Compose / Kubernetes** backed by **PostgreSQL 17 (`pgvector`)**, **Redis** (Streams + Pub/Sub), and **MinIO / S3**—no local `uv run omni-bi serve` or SQLite database is used in runtime operation. `compose.yaml` starts `postgres`, `redis`, `minio`, `migrate`, `vernier-worker`, and `vernier-api` by default (zero optional profiles required for core storage). `SQLiteStore`/`SQLiteJobQueue` remain strictly as opt-in test adapters for fast offline unit tests.

```bash
cp .env.example .env                    # set LLM_* and INTERNAL_JWT_SECRET (>= 32 chars)
docker compose up -d --build
docker compose --profile search --profile docs --profile actions up -d
docker compose logs -f vernier-api vernier-worker
docker compose exec vernier-api alembic current
docker compose exec vernier-api omni-bi doctor
docker compose exec vernier-api pg_dump "$OMNI_DATABASE_URL" > backup.sql   # managed PITR in prod
docker compose --profile search --profile docs --profile actions config --quiet
```

**npm scripts** (`web/package.json`):

| Script | What it does |
| :--- | :--- |
| `dev` | Vite dev server with hot reload; proxies `/v1` and `/healthz` to `OMNI_API_URL` (default `http://127.0.0.1:8000`). |
| `build` | Type-checks (`tsc -b`) and builds to `web/dist`, which FastAPI serves. |
| `typecheck` | `tsc -b` only. |
| `lint` | `oxlint src e2e`. |
| `test` | Vitest unit and component tests (`src/**/*.test.{ts,tsx}`; `.tsx` files opt into jsdom). |
| `e2e` | Playwright behavioural test against a real backend with a mock model. |
| `e2e:mobile` | The v0.2 scenario (`tests/fixtures/mock_script_v02_mobile.json`) at 390×844, then 1280×800: no horizontal overflow, card/table toggle, ego recenter, chart readout, sheet close via ✕ and Back. |
| `e2e:board` | Investigation layouts, persisted pins, selective expansion, mobile transforms, and blocked-source clips at 1280×800 and 390×844, using a real localhost server with fixture-only public acquisition. |
| `screenshots` | Regenerates the images in `docs/images/` (§14): `guide` (desktop workbench), `guide-v02` (v0.2 mobile and desktop), then `guide-v03` (Investigation Board, Manual Clip Card, and Learning Drawer). |
| `preview` | Serves the built bundle with Vite. |

## 2. Codebase map

Every module has a docstring stating its single responsibility. `tests/unit/test_docs.py` fails if a module or component is missing from this map.

### Backend (`src/omni_bi/`)

| Module | Responsibility |
| :--- | :--- |
| `omni_bi/__init__.py` | Package version. |
| `omni_bi/cli.py` | Typer CLI: `serve`, `worker`, `ingest`, `plugins`, `semantic import/export`, `schema`, `backup`, `restore`, `version`. |
| `omni_bi/config.py` | `Settings` (pydantic-settings), `McpServerConfig`, data-dir paths, `modular` property. |
| `omni_bi/config_loader.py` | Pydantic-validated `config/*.yaml` and `config/prompts/*.yaml` loader, `YamlConfigSettingsSource`, legacy `.env` scanner, and starter YAML renderer. |
| `omni_bi/models.py` | Canonical Pydantic models, event types and payload models. This is the single source of truth. |
| `omni_bi/project_models.py` | Project, shared-source request, and reversible adaptation records. |
| `omni_bi/acquisition_models.py` | Blocked acquisition state and allowlisted public metadata. |
| `omni_bi/investigation_models.py` | Canonical entities, provenance statements, edges, canvas, and transform models. |
| `omni_bi/learning_models.py` | Memory, playbook, adaptation review and decision outcome contracts. |
| `omni_bi/telemetry.py` | Project source observations, score thresholds and ranking protocol. |
| `omni_bi/telemetry_usage.py` | Pillar 3 usage/cost telemetry, USD cost estimator, `usage_scope()` contextvar, and hard monthly token budget checks. |
| `omni_bi/source_acquisition.py` | Turn an acquisition result into a project document or blocked-source record. |
| `omni_bi/manual_clip.py` | Local HTML/PDF/image validation, extraction, and transactional attachment. |
| `omni_bi/view_models.py` | Strict spec models for the mobile-first view kinds: `KpiStripSpec`, `CardListSpec`, `EgoExplorerSpec`, `AnomalyCardSpec`, `ComparisonMatrixSpec`. |
| `omni_bi/services.py` | Composition root: builds stores, LLM, fetcher, search and the plugin registry; `context()` builds a `PluginContext`; `ingest()`. |
| `omni_bi/knowledge.py` | Document normalization, chunking, embedding and persistence. |
| `omni_bi/semantic.py` | Semantic-layer service: create/patch, keyword search, YAML import/export, and `endorse_run` (a run's successful SQL → `endorsed_query`). |
| `omni_bi/digest.py` | Deterministic, LLM-free digest builders: dataset shape detection, KPI strip, column-aware and document starter questions. |
| `omni_bi/starters.py` | `build_digests` at ingest time, optional `enrich_digests` LLM polish (8 s budget, falls back), and `starter_state` for the empty thread. |
| `omni_bi/redact.py` | Redaction for anything shown in the timeline, replay or logs. |
| `omni_bi/net/__init__.py` | Network egress boundary package. |
| `omni_bi/net/egress.py` | `SafeFetcher`: SSRF-safe HTTP. Every hop, including redirects, must resolve to a public IP. |
| `omni_bi/net/acquisition.py` | Unified checked network acquisition; page, feed and public API paths. |
| `omni_bi/net/politeness.py` | Per-origin robots rules, domain throttling and bounded `Retry-After` handling. |
| `omni_bi/net/http_cache.py` | Hishel SQLite conditional HTTP cache. |
| `omni_bi/net/extract.py` | Structured metadata, block classification and article extraction. |
| `omni_bi/net/browser.py` | Optional sandboxed Chromium rendering with mediated same-origin resources. |
| `omni_bi/net/providers.py` | Optional public search/reader adapters and provider response checks. |
| `omni_bi/investigation/__init__.py` | Investigation package. |
| `omni_bi/investigation/manager.py` | Bounded transform jobs, replay, cache keys, and resolution handoff. |
| `omni_bi/investigation/preview.py` | Re-encode bounded local evidence images as metadata-free canvas thumbnails. |
| `omni_bi/investigation/resolver.py` | Identity normalization, reversible resolution groups and contradictions. |
| `omni_bi/investigation/store.py` | Protocol separating jobs, evidence and canvas operations from SQLite. |
| `omni_bi/net/search.py` | `SearchProvider` protocol, SearXNG client and `minimize_query`. |
| `omni_bi/store/__init__.py` | Storage package. |
| `omni_bi/store/base.py` | `MetadataStore`, `AnalyticsStore` and `BlobStore` protocols. Code outside `store/` depends only on these. |
| `omni_bi/store/sqlite_store.py` | `SQLiteStore`, composed from the mixins below. |
| `omni_bi/store/sqlite_base.py` | Connection, DDL and migrations (`meta` version), plus the `asyncio.to_thread` helper. |
| `omni_bi/store/sqlite_knowledge.py` | Documents, hybrid FTS5 + sqlite-vec search (RRF), and datasets (legacy `entities`/`edges` dropped in migration `0012`). |
| `omni_bi/store/sqlite_runs.py` | Threads, runs, ordered events, views and decisions, including each run's and view's `provenance_json`. |
| `omni_bi/store/sqlite_projects.py` | Project state, source links, and atomic name/audit updates and rollback. |
| `omni_bi/store/sqlite_acquisition.py` | Blocked-source records and atomic manual resolution. |
| `omni_bi/store/sqlite_investigation.py` | Project evidence, judgement transactions and canvas state. |
| `omni_bi/store/sqlite_investigation_schema.py` | Schema migration and shared canvas/blocked node writes. |
| `omni_bi/store/sqlite_learning.py` | Scoped memory, adaptation reviews, playbooks, and decision outcome persistence. |
| `omni_bi/store/sqlite_learning_rows.py` | SQLite codecs and writes for memory, playbooks, and the audit log. |
| `omni_bi/store/sqlite_learning_schema.py` | Schema-six migration for learning records and decision outcomes. |
| `omni_bi/store/sqlite_telemetry.py` | Deduplicated source observations, citation yield and routing-flag rollback. |
| `omni_bi/store/sqlite_working_brief.py` | Transactional five-run working brief compaction. |
| `omni_bi/store/sqlite_transform_jobs.py` | Persisted job transitions, SSE replay and TTL cache. |
| `omni_bi/store/sqlite_project_schema.py` | Schema 3 migration, one-time legacy backfill, and shared project lookup/link helpers. |
| `omni_bi/store/sqlite_semantic.py` | `semantic_entries` CRUD (unique by project and name, name-sorted lists). |
| `omni_bi/store/sqlite_digests.py` | `source_digests` upsert (one digest per source) and recent-digest listing. |
| `omni_bi/store/sqlite_approvals.py` | Approvals (digest-bound, exactly-once) and workspace settings. |
| `omni_bi/store/sqlite_pipeline.py` | `pipeline_runs`, `sync_schedules`, and `dlq_records` persistence (matches Alembic `0002`). |
| `omni_bi/store/sqlite_reports.py` | `ReportsMixin`: versioned `living_reports` and `report_versions` persistence (tables from Alembic `0007`). |
| `omni_bi/store/sqlite_ontology.py` | `OntologyMixin`: typed `ontology_nodes`, `ontology_edges`, cross-project links, and `thread_memory` persistence (tables from Alembic `0007`). |
| `omni_bi/store/sqlite_packs.py` | `PacksMixin`: persisted `enabled` toggles and custom `ResearchPack` blueprints (table from Alembic `0007`). |
| `omni_bi/store/sqlite_skills.py` | `SkillsMixin`: CRUD and atomic skill replacement for `plugins` and `skills` (tables from Alembic `0010`). |
| `omni_bi/store/sqlite_batches.py` | `BatchJobsMixin`: CRUD, `max_in_flight` claiming, retries, DLQ, and rollups for `batch_jobs` / `batch_job_items`. |
| `omni_bi/store/sqlite_settings.py` | `SettingsMixin`: SQLite persistence for `runtime_settings`, encrypted `llm_providers`, and `agent_memory`. |
| `omni_bi/store/duckdb_store.py` | Lock-free `:memory:` read-only DuckDB query runner over immutable Silver Parquet snapshots. |
| `omni_bi/store/duckdb_entities.py` | Parameterized candidate name and country blocking. |
| `omni_bi/store/sql_guard.py` | Static SQL validator (single `SELECT`/`WITH`; no DDL/DML/`COPY`/`ATTACH`/…). |
| `omni_bi/store/blob_store.py` | Content-addressed `data/blobs/<sha256>`. |
| `omni_bi/store/s3_blob_store.py` | S3 / MinIO content-addressed Bronze blobs & Silver Parquet storage with read-through local cache. |
| `omni_bi/store/redis_setup.py` | Redis Streams & Pub/Sub topology constants and idempotent `XGROUP CREATE ... MKSTREAM` bootstrap. |
| `omni_bi/store/redis_bus.py` | `RedisEventBus`: multi-replica Pub/Sub SSE fan-out, control channels, and Streams/DLQ helpers. |
| `omni_bi/store/postgres_base.py` | `asyncpg` pool, `pgvector` registration, dynamic `document_chunks` + GIN FTS indexes, and helpers. |
| `omni_bi/store/postgres_store.py` | `PostgresStore`: v2.x `MetadataStore` composition over 21 PostgreSQL mixins. |
| `omni_bi/store/postgres_knowledge.py` | Hybrid `tsvector` + `pgvector` RRF search and datasets (legacy `entities`/`edges` dropped in migration `0012`). |
| `omni_bi/store/postgres_runs.py` | Threads, runs, row-locked monotonic `run_events`, views, and decisions. |
| `omni_bi/store/postgres_approvals.py` | Digest-bound CAS approvals and workspace settings. |
| `omni_bi/store/postgres_semantic.py` | `semantic_entries` CRUD on PostgreSQL. |
| `omni_bi/store/postgres_digests.py` | `source_digests` upsert and recent-digest listing on PostgreSQL. |
| `omni_bi/store/postgres_projects.py` | Project lifecycle, source links, auto-naming, and state on PostgreSQL. |
| `omni_bi/store/postgres_acquisition.py` | Blocked sources and manual clips on PostgreSQL. |
| `omni_bi/store/postgres_investigation.py` | Canonical entities, statements, links, judgements, and canvas on PostgreSQL. |
| `omni_bi/store/postgres_learning.py` | Learned memory, adaptations, playbooks, and decision outcomes on PostgreSQL. |
| `omni_bi/store/postgres_working_brief.py` | Periodic working brief compaction on PostgreSQL. |
| `omni_bi/store/postgres_telemetry.py` | Source telemetry and citation yield on PostgreSQL. |
| `omni_bi/store/postgres_transform_jobs.py` | Durable transform jobs, replay events, and TTL cache on PostgreSQL. |
| `omni_bi/store/postgres_pipeline.py` | `pipeline_runs`, `sync_schedules`, and `dlq_records` on PostgreSQL. |
| `omni_bi/store/postgres_watches.py` | Recurring watches CRUD and due queries on PostgreSQL. |
| `omni_bi/store/postgres_security.py` | Project RBAC memberships and Fernet encrypted secrets on PostgreSQL. |
| `omni_bi/store/postgres_governance.py` | Local users, project token budgets, audit log, and usage telemetry on PostgreSQL. |
| `omni_bi/store/postgres_reports.py` | Versioned `living_reports` and `report_versions` on PostgreSQL. |
| `omni_bi/store/postgres_ontology.py` | `ontology_nodes`, `ontology_edges`, cross-project links, and `thread_memory` on PostgreSQL. |
| `omni_bi/store/postgres_packs.py` | Built-in overrides and custom `ResearchPack` blueprints on PostgreSQL. |
| `omni_bi/store/postgres_skills.py` | Runtime-installed `plugins` and `skills` persistence on PostgreSQL. |
| `omni_bi/store/postgres_batches.py` | Transactional `batch_jobs` and `batch_job_items` persistence with rollups on PostgreSQL. |
| `omni_bi/store/postgres_settings.py` | `PostgresSettingsMixin`: PostgreSQL persistence for `runtime_settings`, encrypted `llm_providers`, and `agent_memory`. |
| `omni_bi/harness/__init__.py` | Harness package. |
| `omni_bi/harness/llm.py` | `LLMClient` protocol, OpenAI-compatible client (also used for OpenRouter), `MockLLMClient`, hashing embedder. |
| `omni_bi/harness/events.py` | `EventBus` (persist then fan out), SSE serialization, `StepRecorder`. |
| `omni_bi/harness/intents.py` | Tokenization and keyword intent detection. |
| `omni_bi/harness/probes.py` | Dataset, document and web probes used by routing. |
| `omni_bi/harness/routing.py` | `SourceRouter` & `compute_data_coverage`: builds and emits the source plan and classifies workspace coverage (`SUFFICIENT`, `PARTIAL`, `MISSING`). |
| `omni_bi/harness/web_organizer.py` | `WebOrganizer`: Stage 2 search-first acquisition, Bronze/Silver indexing, and deterministic table/metric extraction into `web_extracted_<run_id>` (plus shared `materialize_extracted_table()`). |
| `omni_bi/harness/research_planner.py` | `ResearchPlanner`: v1.1 local-first coverage audit, `ResearchPack` selection, 4–6 facet planning, semaphore-bounded parallel acquisition, and `research_compare_<run_id>` extraction. |
| `omni_bi/harness/context_manager.py` | `ContextManager`: 3-tier token-budgeted persistent context (`<= 700` project state, `<= 500` thread memory + last 3 turns, dynamic turn evidence) and 4-turn rolling compression (LLM in dev/prod, deterministic fallback). |
| `omni_bi/harness/auto_visualizer.py` | `ensure_mandatory_view`: deterministic fallback `ViewSpec` synthesizer (`kpi_strip`, `chart`, `table`, or `brief`) guaranteeing zero text-only runs. |
| `omni_bi/harness/prompts.py` | Stability-ordered prompt assembly: static rules → approved knowledge → project memory → profiles → history → source plan → question (§5.1). |
| `omni_bi/harness/reflector.py` | Asynchronous, deduplicated lessons and playbook drafts from execution events and explicit user feedback. |
| `omni_bi/harness/engine.py` | `RunEngine`: the 5-stage loop (`Probe -> Auto-Acquire/Organize -> Analyze -> Mandatory View Gate -> Action/Complete`) with an active safety timeout. |
| `omni_bi/harness/dispatch.py` | Runs one tool or action call as a visible, timed step; creates approval requests; feeds each result to the provenance collector. |
| `omni_bi/harness/provenance.py` | `ProvenanceCollector`: harvests SQL, row coverage, verbatim passages, freshness and uncertainty flags from real tool results (§5). |
| `omni_bi/harness/runner.py` | `RunManager`: start, cancel, decide (exactly-once), and crash recovery. |
| `omni_bi/plugins/__init__.py` | Plugin package. |
| `omni_bi/plugins/protocols.py` | `Ingestor`, `Tool`, `Visualizer`, `Action`, `Transform`, and shared context and results. |
| `omni_bi/plugins/packs.py` | `ResearchPack`, `BUILTIN_PACKS` (`general`, `pharma_medicine`, `software_tech`, `finance_market`), and deterministic `select_pack_for_query()`. |
| `omni_bi/plugins/skill_models.py` | Core domain models (`PluginRecord`, `PluginBundleResult`, `PluginRollbackRequest`, `BundleValidationError`) wrapping `vernier_contracts.skills`. |
| `omni_bi/plugins/bundle_importer.py` | Facade for universal plugin importing and SSRF-safe remote archive fetching. |
| `omni_bi/plugins/bundle_archive.py` | Archive hygiene guards (zip-bomb/symlink/traversal), deterministic `.tar.gz` packer, and blob persistence. |
| `omni_bi/plugins/bundle_parser.py` | Manifest, YAML frontmatter, `hooks/hooks.json`, `.mcp.json`, and Tier A/B/C trust classifier. |
| `omni_bi/plugins/lifecycle.py` | Plugin version history, non-clobbering `pending_upgrade` staging/promotion, Redis reload broadcast, and unified diffs. |
| `omni_bi/plugins/builtin_skills.py` | Virtual read-only `SkillSpec` projection bridging built-in/custom `ResearchPack`s into the Skills Catalog. |
| `omni_bi/plugins/registry.py` | Discovery (built-ins, `OMNI_PLUGIN_DIRS`, entry points), validation and OpenAI tool schemas. |
| `omni_bi/plugins/mcp_adapter.py` | Read-only MCP bridge (§8). |
| `omni_bi/plugins/ingestors/__init__.py` | Built-in ingestors package. |
| `omni_bi/plugins/ingestors/dlt_connector.py` | Incremental `dlt` connector staging Parquet into the Medallion pipeline. |
| `omni_bi/plugins/ingestors/local_dataset.py` | CSV, Parquet or JSON file → Medallion Bronze/Silver Parquet dataset. |
| `omni_bi/plugins/ingestors/rss_news.py` | RSS or Atom feed → deduplicated documents with persisted ETag/Last-Modified state. |
| `omni_bi/plugins/ingestors/web_url.py` | Public page → main-text document with circuit breaker, backoff, and conditional state. |
| `omni_bi/plugins/tools/__init__.py` | Built-in tools package. |
| `omni_bi/plugins/tools/list_sources.py` | Inventory of datasets and documents. |
| `omni_bi/plugins/tools/duckdb_sql.py` | Read-only SQL with a row cap and a timeout. |
| `omni_bi/plugins/tools/doc_search.py` | Hybrid document search. |
| `omni_bi/plugins/tools/web_fetch.py` | Fetches a URL seen in this run and stores it as a citeable document. |
| `omni_bi/plugins/tools/web_search.py` | Opt-in public search with a minimized query; returns leads only. |
| `omni_bi/plugins/tools/lookup_semantic.py` | Keyword search over endorsed semantic entries. |
| `omni_bi/plugins/tools/create_view.py` | Dispatches to a visualizer and persists the `ViewSpec`. |
| `omni_bi/plugins/tools/record_decision.py` | Persists a `Decision`. Evidence must have been observed in this run. |
| `omni_bi/plugins/visualizers/__init__.py` | Built-in visualizers package. |
| `omni_bi/plugins/visualizers/chart_spec.py` | Categories and series → ECharts option. |
| `omni_bi/plugins/visualizers/table_spec.py` | Columns and rows → grid spec. |
| `omni_bi/plugins/visualizers/graph_spec.py` | Nodes and edges → React Flow layout. |
| `omni_bi/plugins/visualizers/brief_spec.py` | Cited Markdown. |
| `omni_bi/plugins/visualizers/kpi_strip_spec.py` | 1–6 headline numbers with delta, tone and sparkline. |
| `omni_bi/plugins/visualizers/card_list_spec.py` | Entity cards (≤3 primary fields, unique IDs) with optional table toggle. |
| `omni_bi/plugins/visualizers/ego_explorer_spec.py` | One focal entity and its one-hop neighbours; drops duplicates and self-links, sorts by relation. |
| `omni_bi/plugins/visualizers/anomaly_card_spec.py` | One flagged deviation: severity, observed vs expected, sparkline, follow-up prompt. |
| `omni_bi/plugins/visualizers/comparison_matrix_spec.py` | 2–6 entities × grouped rows; every row must have one value per entity. |
| `omni_bi/plugins/actions/__init__.py` | Built-in actions package. |
| `omni_bi/plugins/actions/export_report.py` | Decision brief (`md`/`html`/`pdf`/`docx` + optional Fact-Check Appendix) → `data/exports/` (approval required). |
| `omni_bi/plugins/actions/webhook.py` | Decision summary → `WEBHOOK_URL` (approval required). |
| `omni_bi/plugins/transforms/__init__.py` | Built-in transform package. |
| `omni_bi/plugins/transforms/_evidence.py` | Shared transform evidence and snapshot helpers. |
| `omni_bi/plugins/transforms/sec_edgar.py` | SEC filings and public issuer evidence. |
| `omni_bi/plugins/transforms/rdap_ct.py` | Exact-domain public registration and certificate evidence. |
| `omni_bi/plugins/transforms/healthcare_npi_cms.py` | NPPES and CMS public provider records. |
| `omni_bi/plugins/transforms/wikidata_academic.py` | Public knowledge and academic registries. |
| `omni_bi/plugins/transforms/local_exiftool.py` | Offline metadata from a project-linked local document. |
| `omni_bi/plugins/transforms/web_pivot.py` | Search-based public leads and bounded acquisition. |
| `omni_bi/api/__init__.py` | API package. |
| `omni_bi/api/app.py` | `create_app`: `/v1` routers, health router (`/healthz`, `/readyz`), lifespan (recovery) and the SPA mount from `web/dist`. |
| `omni_bi/api/deps.py` | `ServicesDep`, `RunManager` access and the optional `X-API-Key` check. |
| `omni_bi/api/routes/__init__.py` | Route package. |
| `omni_bi/api/routes/health.py` | Unauthenticated `/healthz` liveness and `/readyz` readiness probes. |
| `omni_bi/api/routes/ingest.py` | `POST /v1/ingest` (URL plugins) and `POST /v1/ingest/upload` (files). |
| `omni_bi/api/routes/internal_rpc.py` | Fail-closed `/internal/v1/*` Core Data, LLM Gateway & Egress RPC gateway (11 routes) for `vernier-harness`. |
| `omni_bi/api/routes/internal_plugins.py` | Internal `/internal/v1/plugins/{plugin_id}/bundles/{bundle_sha256}` SHA-256 tarball streaming for `vernier-harness`. |
| `omni_bi/api/routes/skills.py` | Runtime plugin install/approve/disable/rollback/delete/diff and `/v1/skills*` catalog routes (Phases 4–5). |
| `omni_bi/api/routes/batches.py` | Bulk orchestration routes (`POST /v1/batches`, list, detail, cancel) fanning out to Redis Streams (Phase 5). |
| `omni_bi/api/routes/documents.py` | List, search and get documents. |
| `omni_bi/api/routes/datasets.py` | List, get, and read-only preview datasets (`/v1/datasets/{id}/preview`). |
| `omni_bi/api/routes/threads.py` | Threads, and starting runs. |
| `omni_bi/api/routes/runs.py` | Run status, events, SSE stream, views, approvals and cancel. |
| `omni_bi/api/routes/approvals.py` | List approvals and decide on them. |
| `omni_bi/api/routes/decisions.py` | Decision log, decision detail and view lookup. |
| `omni_bi/api/routes/plugins.py` | Plugin catalogue with schemas and availability. |
| `omni_bi/api/routes/projects.py` | Project settings, archival, and shared source links. |
| `omni_bi/api/routes/reports.py` | Living report read, Blueprint CRUD, Diffs, enriched block provenance, and `pdf`/`docx`/`markdown`/`html` Fact-Check export (`/v1/projects/{project_id}/report*`). |
| `omni_bi/api/routes/ontology.py` | Domain ontology subgraph query and targeted entity expand (`/v1/projects/{project_id}/ontology*`). |
| `omni_bi/api/routes/extensions.py` | Extensions Catalog, custom Research Pack CRUD, and MCP server probe (`/v1/extensions*`). |
| `omni_bi/ontology/__init__.py` | Typed domain ontology package exports. |
| `omni_bi/ontology/schema.py` | `OntologyNode`, `OntologyEdge`, `ExtractedTriple`, `CrossProjectLink`, and API models. |
| `omni_bi/ontology/resolver.py` | `canonical_key()`, alias-merging dedup, edge remapping, and top-N centrality subgraph ranker. |
| `omni_bi/ontology/extractor.py` | Small-model-safe strict JSON triple extractor (`<= 2500` chars, `<= 8` triples, pack coercion). |
| `omni_bi/reports/__init__.py` | Living multi-block report package exports. |
| `omni_bi/reports/models.py` | `BlockKind`, `ReportBlock`, `BlockProvenanceResponse`, `LivingReport`, `ReportPatch`, `ReportVersionSummary`, `ReportExportRequest` (`pdf`/`docx`/`markdown`/`html`, `include_fact_check_appendix`). |
| `omni_bi/reports/patcher.py` | Pure-Python `apply_report_patches()` (with smart block merging), `export_report_markdown()`, XSS-safe `export_report_html()` (with inline SVG rich charts + `@page` print CSS), and `render_appendix_html()`. |
| `omni_bi/reports/fact_check.py` | Project-scoped `build_block_provenance()`, `build_fact_check_appendix()`, and `build_decision_fact_check_appendix()` (SQL, Silver Parquet snapshots + 5-row previews, doc hashes/timestamps/quotes, run lineage). |
| `omni_bi/reports/chart_svg.py` | Zero-JS/zero-CDN pure-Python XML-escaped SVG renderer covering all 27 `VizType` specs (+ legacy charts, bundled `assets/worldMini.json`) and `svg_to_png_bytes()` via CairoSVG. |
| `omni_bi/reports/exporters.py` | Offline WeasyPrint PDF (`_DenyAllURLFetcher` blocking all external/file schemes) and `python-docx` DOCX exporters (2× PNG charts + Fact-Check Appendix) for Living Briefs and Decisions. |
| `omni_bi/reports/block_matcher.py` | Deterministic `resolve_patch_operation()` preventing duplicate singleton and overlapping-title report blocks. |
| `omni_bi/reports/blueprints.py` | Canonical `ReportBlueprint` defaults per Research Pack, legacy report backfill, `max_slots`-bounded evolution, and Layer-2 slot summary refresh. |
| `omni_bi/reports/diff_engine.py` | Structured `ReportVersionDiff` / `BlockDiff` computation (KPI deltas, new sources), `apply_locked_suggestion_to_report()`, and `merge_locked_suggestion_diffs()`. |
| `omni_bi/reports/reconciler.py` | Two-stage Blueprint reconciler (`reconcile_turn_into_report()`), multi-dataset `snapshot_id` matching (`_matching_sql_lineage()`), singleton `kpi_sparkline_grid` dedupe, locked-slot staging, and grounded `preferred_viz_types` derivation. |
| `omni_bi/reports/synthesizer.py` | Deterministic Turn 1 report builder, follow-up `ReportPatch` generator, and optional LLM JSON patch parser. |
| `omni_bi/api/routes/investigation.py` | Canvas, evidence, reversible judgement, clip, and job/stream routes. |
| `omni_bi/api/routes/learning.py` | Adaptation review, source reliability, playbooks, and decision outcomes. |
| `omni_bi/api/routes/semantic.py` | Semantic CRUD (`/v1/semantic`) and `POST /v1/runs/{id}/endorse`. |
| `omni_bi/api/routes/pipelines.py` | Async Medallion sync triggers (`202`), run status, and DLQ inspection/replay (`/v1/pipelines/*`). |
| `omni_bi/watch_models.py` | Pydantic models for recurring SQL watches (`Watch`, `WatchCreate`, `WatchPatch`). |
| `omni_bi/backup.py` | Atomic `.tar.zst` backup (SQLite online backup + WAL + Silver/Bronze + SHA-256 manifest) and verified restore. |
| `omni_bi/security/__init__.py` | Security package exports. |
| `omni_bi/security/secrets.py` | `SecretsCipher`: Fernet envelope encryption (`fernet:v1:`) for connector configs and secret overrides. |
| `omni_bi/security/auth.py` | `local` (Argon2 + cookie), `forward_auth`, and `oidc` (PKCE + JWKS) authentication handlers. |
| `omni_bi/security/audit.py` | Pillar 2 append-only security/governance audit logger with secret redaction and JSONL/CSV formatters. |
| `omni_bi/security/principal_jwt.py` | Fail-closed HS256 `X-Vernier-Principal` JWT signing/verification, optional `X-Vernier-Service-Auth`, and `InternalPrincipalDep`. |
| `omni_bi/security/rbac.py` | Hierarchical project RBAC (`viewer < analyst < approver < admin`), capability sets, and `access.yaml` extension guards. |
| `omni_bi/store/sqlite_watches.py` | SQLite CRUD and due-watch queries for `watches`. |
| `omni_bi/store/sqlite_security.py` | SQLite persistence for `project_memberships` and Fernet `encrypted_secrets`. |
| `omni_bi/store/sqlite_governance.py` | SQLite persistence for `local_users`, `projects.monthly_token_budget`, `audit_events`, and `usage_telemetry`. |
| `omni_bi/api/routes/admin.py` | Admin-only audit log, usage telemetry, project budget pill, and full local user CRUD + per-user quotas (`/v1/admin/users*`). |
| `omni_bi/api/routes/settings.py` | v2.1 user preferences (`USER.md`), `/v1/models/available`, live `/v1/admin/settings/limits`, and Fernet-encrypted `/v1/admin/providers*`. |
| `omni_bi/runtime_settings.py` | `RuntimeConfigCache`, `ensure_default_providers()` (`openrouter`/`ollama-local`), `load_security_settings()`, and Redis Pub/Sub reload (`30s` safety poll). |
| `omni_bi/llm_gateway.py` | Zero-trust Core-only multi-provider LLM router (`openai`, `openrouter`, `azure`, `openai_compat`, `anthropic`, `gemini`), cache breakpoints, pricing, and SSRF validation. |
| `omni_bi/provider_probe.py` | SSRF-safe LLM provider connectivity probe (`ALLOW_PRIVATE_LLM_HOSTS`, always blocking link-local/metadata) and key masking. |
| `omni_bi/plugins/ingestors/docling_parser.py` | Optional Docling Serve document parser with Bronze-first landing and `pypdf`/DOCX XML fallbacks. |
| `omni_bi/plugins/actions/trigger_workflow.py` | HMAC-SHA256 signed n8n/Windmill webhook action (HITL approval required). |
| `omni_bi/plugins/actions/notify.py` | Apprise multi-channel notification action (HITL approval required). |
| `omni_bi/api/routes/watches.py` | Recurring watches CRUD and manual enqueue (`/v1/watches/*`). |
| `omni_bi/api/routes/auth.py` | Login/logout, OIDC PKCE flow, `/v1/auth/me`, project RBAC memberships, and admin secret overrides. |
| `omni_bi/api/routes/workspace.py` | Workspace status and web-search opt-in. |
| `omni_bi/pipeline/__init__.py` | Resilient Medallion pipeline package exports. |
| `omni_bi/pipeline/models.py` | `PipelineStage`, `SyncSchedule`, `QualityCheckResult`, `QualityReport`, `PipelineRun`, `DlqRecord`. |
| `omni_bi/pipeline/quality.py` | Pandera quality gate: `snake_case` normalization, null spikes, schema drift, DLQ split. |
| `omni_bi/pipeline/medallion.py` | Immutable Bronze → Silver Parquet writer and isolated DuckDB profiler. |
| `omni_bi/pipeline/dlq.py` | Dead-Letter Queue persistence and replay onto new immutable Silver snapshots. |
| `omni_bi/worker/__init__.py` | Isolated background worker package exports. |
| `omni_bi/worker/queue.py` | `JobQueue` protocol and offline test `SQLiteJobQueue` (`idempotency_key` dedupe, `2^attempt` backoff, stale-lock reclaim). |
| `omni_bi/worker/postgres_queue.py` | `PostgresJobQueue`: multi-pod-safe PostgreSQL queue over `worker_jobs` using `FOR UPDATE SKIP LOCKED`. |
| `omni_bi/worker/tasks.py` | Worker `TaskRegistry` (`noop`, `pipeline_sync`, `dlq_replay`). |
| `omni_bi/worker/runner.py` | `WorkerRunner` loop with periodic heartbeats and graceful `SIGTERM`/`SIGINT` drain. |
| `omni_bi/worker/batch_consumer.py` | Redis Streams consumer for `bulk_ingest` and `bulk_transform` batch items with retry backoff and DLQ. |

### Shared v2 Contracts, Harness & Sandbox (`src/vernier_*`)

| File | Responsibility |
| :--- | :--- |
| `vernier_contracts/__init__.py` | Public exports for shared Pydantic v2 wire contracts (no `omni_bi` imports). |
| `vernier_contracts/principal.py` | Signed `PrincipalContext` JWT claims and canonical SHA-256 `args_digest` helper. |
| `vernier_contracts/jobs.py` | `RunJob`, `RunBudget`, `CheckpointState`, `BatchJob`, and `SubJob` schemas. |
| `vernier_contracts/batches.py` | `BatchCreateRequest`, `BatchSubJobMessage`, `BatchJobCounts`, `BatchJobDetail`, and `LearningCompletedEvent`. |
| `vernier_contracts/rpc.py` | Internal Core RPC request/response models and token refresh/reissue schemas. |
| `vernier_contracts/sandbox.py` | `SandboxExecRequest`, `SandboxInlineFile`, `SandboxOutputFile`, `SandboxExecResponse`, and health/bundle models. |
| `vernier_contracts/skills.py` | `PluginManifest`, `SkillSpec`, `SkillVersion`, `SkillCommandSpec`, `SubagentSpec`, `HookSpec`, and reload events. |
| `vernier_contracts/streams.py` | Canonical Redis Streams, consumer groups, and Pub/Sub channel constants (`plugins:reloaded`, `settings:updated`). |
| `vernier_contracts/settings_v2.py` | Shared v2.1 `RuntimeLimitsConfig` (`allow_user_model_override`), `SecuritySettingsConfig`, `ModelCatalogItem`, `LlmProviderPublic`, `UserPreferences`, and `SettingsUpdatedEvent`. |
| `vernier_contracts/reports_v2.py` | Shared v2.1 Phase 3 contracts (`VizType`, `RichVizSpec`, `SectionSlot`, `ReportBlueprint`, `BlueprintEvolutionPatch`, `BlockDiff`, `ReportVersionDiff`, `ReportReconciliationBundle`). |
| `vernier_harness/__init__.py` | Standalone 7-pillar Harness package version. |
| `vernier_harness/app.py` | FastAPI `/healthz` + `/readyz` entrypoint owning `HarnessOrchestrator` lifespan. |
| `vernier_harness/config.py` | Environment and DB-backed runtime config loader (`llm_gateway_mode: core\|direct`) for `vernier-harness`. |
| `vernier_harness/prompts.py` | v2.1 5-layer grounded system prompt templates (`LAYER_0_CONSTITUTION`–`LAYER_4_DYNAMIC_TEMPLATE`) and `<untrusted_data>` quarantine helpers. |
| `vernier_harness/llm.py` | `CoreGatewayHarnessLLM` (default `LLM_GATEWAY_MODE=core`), direct OpenAI/OpenRouter/Mock fallback, transient `404` retry, cached tokens, and cost metadata. |
| `vernier_harness/pg_store.py` | Direct `asyncpg` persistence for checkpoints, bounded memory, skill index, events, and usage telemetry. |
| `vernier_harness/pg_phase5.py` | `HarnessPhase5PgMixin`: batch item claiming/rollups, structured Reflector event queries, and draft skill writes. |
| `vernier_harness/memory.py` | Pillar 4: Hermes-style bounded memory with optimistic CAS versioning and frozen `INIT` snapshots. |
| `vernier_harness/context.py` | Pillar 2: Frozen-prefix 6-slot context manager and message pruning. |
| `vernier_harness/tools.py` | Pillar 3: `CoreRpcClient` with JWT refresh/reissue and Claude Code tool alias mapper. |
| `vernier_harness/permission.py` | Pillar 5: Zero-trust `PermissionGate` (`ALLOW`/`ASK`/`DENY`), `allowed-tools` intersection, and Tier B script guard. |
| `vernier_harness/verifier.py` | Pillar 6: Pre-commit citation grounding and numeric consistency verifier. |
| `vernier_harness/sandbox_client.py` | `SandboxClient` HTTP wrapper and path-jailed Claude Code alias command builder. |
| `vernier_harness/skills_runtime.py` | Hot-reloading `SkillRegistryCache`, pinned `SKILL.md` frontmatter/resources loader, and hook runner. |
| `vernier_harness/subagents.py` | Bounded plugin subagent executor (`max_depth=1`) enforcing `PermissionGate` and shared budgets. |
| `vernier_harness/loop.py` | Pillar 1: Checkpointed state-machine agent loop (`SessionStart`/`Stop` hooks, `PreToolUse`/`PostToolUse`). |
| `vernier_harness/report_reconciler.py` | Two-stage `BlueprintRouter` + `SectionMerger` emitting `SlotUpdateProposal` and `RichVizSpec` charts honoring slot `preferred_viz_types` (zero `omni_bi` imports). |
| `vernier_harness/batch_runner.py` | `bulk_research` fan-out consumer for `vernier:jobs:harness:batch` with backoff retries and DLQ. |
| `vernier_harness/reflector.py` | Pillar 7: Prompt-injection-safe `ReflectorWorker` drafting `origin='learned'`, `status='draft'` `SKILL.md`s. |
| `vernier_harness/orchestrator.py` | Redis Streams consumer group orchestrator (`XAUTOCLAIM`, DLQ, hot-reload Pub/Sub, batch & Reflector tasks). |
| `vernier_sandbox/__init__.py` | Zero-secret sandbox package version. |
| `vernier_sandbox/server.py` | Warm Sandbox Pool FastAPI server with startup disk scan and refcounted LRU bundle cache. |
| `vernier_sandbox/executor.py` | Resource-capped subprocess executor (`0o700` slots, exact `/workspace` substitution, `rlimit`s, task/group cleanup). |

### Frontend (`web/src/`)

| File | Responsibility |
| :--- | :--- |
| `web/src/main.tsx` | React entry; wraps the app in `SheetProvider`. |
| `web/src/App.tsx` | Workspace-wide settings, header, and project workbench selection. |
| `web/src/api/reportTypes.ts` | TypeScript mirrors for Living Reports, Domain Ontology, Research Packs, and Extensions Catalog APIs. |
| `web/src/components/ReportCanvas.tsx` | Editorial 12-column Living Report canvas with `Updated in vN` badges, locked-slot suggestion banners, `RichChartRenderer` integration, block Verify/Ask footers, and live view fallback. |
| `web/src/components/ReportBlueprintDrawer.tsx` | Outline & Blueprint editor supporting drag/button slot reordering, rename, purpose edit, lock/unlock, merge policy, and pinned `preferred_viz_types` chips. |
| `web/src/components/ReportDiffView.tsx` | "What Changed & Why" version diff view displaying KPI delta badges, before/after excerpts, new sources, and Apply/Dismiss buttons for locked suggestions. |
| `web/src/components/views/ProsConsCard.tsx` | Balanced 2-column Strengths vs. Risks/Cons card using semantic ok/danger tokens. |
| `web/src/components/investigation/OntologyNodeCard.tsx` | Compact 2-line type-coded ontology node card for `@xyflow/react`. |
| `web/src/components/investigation/OntologyCanvas.tsx` | Focal radial ontology graph (max 25 nodes, filter pills, Cross-Topic links, node inspector + deep-expand trigger). |
| `web/src/components/ExtensionsCatalog.tsx` | Tabbed Extensions & Skills Catalog slide-over (Research Packs, Connectors, MCP Test, Actions, plus `SkillsCatalog`). |
| `web/src/api/skillTypes.ts` | TypeScript mirrors for runtime plugins, skills, diffs, commands, and `BatchJob` orchestration APIs. |
| `web/src/components/SkillsCatalog.tsx` | Unified Skills Catalog UI: built-in packs, installed plugins, runtime installer, and draft review tab. |
| `web/src/components/SkillDraftDiff.tsx` | Unified Markdown diff, trigger metadata, evidence runs, and version history viewer for skill drafts. |
| `web/src/components/AdminPanel.tsx` | Admin-only governance console (Usage & Budgets, Audit Log + JSONL/CSV export, Models & Policy), embedded in `SettingsWorkspace`. |
| `web/src/api/settingsTypes.ts` | TypeScript mirrors for v2.1 runtime limits, providers, model catalog, user preferences, and admin users. |
| `web/src/components/settings/SettingsWorkspace.tsx` | Unified, role-gated 7-section Settings workspace (`My Preferences`, `Project Settings`, `Models & Providers`, `Limits & Budgets`, `Users & Quotas`, `Security & Skills`, `Usage & Audit Log`). |
| `web/src/components/settings/MyPreferencesSection.tsx` | User theme (synced live), default allowlisted model, export defaults, personal MTD quota bars, and bounded `USER.md` editor. |
| `web/src/components/settings/ProjectSettingsSection.tsx` | Project-level Research Pack, enabled skills, project budget status, and Admin-only web search toggle. |
| `web/src/components/settings/AdminLimitsSection.tsx` | Live DB-backed limits, timeouts, `allow_user_model_override`, and default monthly quota editor broadcasting via Redis Pub/Sub. |
| `web/src/components/settings/AdminUsersSection.tsx` | Admin user creation, role assignment, lock/unlock, password reset, and per-user token/USD quotas. |
| `web/src/components/settings/AdminProvidersSection.tsx` | Admin LLM provider catalog, Fernet key submission (masked display), model allowlist, and live connectivity test. |
| `web/src/components/settings/AdminSecuritySection.tsx` | Admin security governance panel (Tier A auto-activate, HITL toggle, reflector toggle, MCP/SSRF allow/deny lists). |
| `web/src/components/ModelSelectorPill.tsx` | Compact per-run model selector pill querying `/v1/models/available` inside `AskSurface` and `WorkspaceSplit`. |
| `web/src/api/types.ts` | TypeScript mirrors of the backend models and event payloads. |
| `web/src/api/client.ts` | `api.*` REST calls, `apiKey`, `parseSseChunk` and `followRun` (fetch-based SSE with resume and back-off). |
| `web/src/api/investigationTypes.ts` | Typed canvas, evidence and transform job API contracts. |
| `web/src/api/learningTypes.ts` | Typed adaptations, source scores, playbooks, and decision outcome inputs. |
| `web/src/lib/timeline.ts` | Pure reducer: events → `RunView` (steps, plan, approvals, views, answer). |
| `web/src/lib/useRun.ts` | Hook: follows a run's stream and exposes `decide` and `cancel`. |
| `web/src/lib/citations.ts` | `linkCitations`: evidence IDs → `#cite-<id>` links (skips code spans, fenced blocks, URLs, and existing links). |
| `web/src/lib/provenance.ts` | `FLAG_META` (uncertainty flag labels/help), `passageFor` (pill [N] → passage, matched on index *and* source ID), `timeAgo`. |
| `web/src/lib/sheet.ts` | `SheetContext` / `useSheet`: open or close the single app-wide sheet. |
| `web/src/lib/useMediaQuery.ts` | `useMediaQuery`, `useIsMobile` (below 768px) and `useIsCompact` (below 640px); safe when `matchMedia` is missing. |
| `web/src/lib/useProjects.ts` | Project selection, list refresh, and project edit actions. |
| `web/src/lib/useProjectThread.ts` | Loads the active project's thread history and starts scoped runs. |
| `web/src/lib/useStickToBottom.ts` | `ResizeObserver` + directional scroll hook keeping the Analysis rail pinned unless scrolled up. |
| `web/src/lib/workspaceSession.ts` | Per-project memory + `localStorage` cache for active thread, stage mode, rail collapse, scroll position, and last project ID. |
| `web/src/styles/motion.css` | GPU-composited optical precision motion tokens and classes (`prefers-reduced-motion` guarded). |
| `web/src/components/LearningDrawer.tsx` | Scoped audit and review controls, source reliability, playbook activation/rerun, and RBAC-gated learned `SKILL.md` draft approval with diffs. |
| `web/src/components/DecisionCheckIn.tsx` | Decision outcome and review date editing. |
| `web/src/lib/format.ts` | `showValue`: display text for any cell value. |
| `web/src/lib/chartTheme.ts` | Vernier ECharts light/dark palette and `buildChartOption` helper. |
| `web/src/lib/useTheme.ts` | Persisted light/dark `.dark` class hook and `useIsDark` observer. |
| `web/src/components/VernierLogo.tsx` | Geometric Vernier caliper SVG mark and wordmark. |
| `web/src/components/AskSurface.tsx` | State A idle omnibox: questions, URL/RSS paste, drag-and-drop file pill, and ≤3 starter chips. |
| `web/src/components/WorkspaceSplit.tsx` | State B split workbench: collapsible `AnalysisRail` + `InsightStage` (`Report | Ontology | Data`) + live mobile rail drawer + optical scanner facets. |
| `web/src/components/DataHub.tsx` | Unified `Data` destination: sources, Medallion pipeline health badges, DLQ replay, and Metrics & Rules tab. |
| `web/src/components/ActionHub.tsx` | Unified `Actions` destination: pending HITL approvals, decisions log/check-ins, and action channels. |
| `web/src/components/MobileNav.tsx` | Phone-only 3-tab bottom bar (`Workspace`, `Data`, `Actions`) with sliding active indicator pill and badges. |
| `web/src/components/WorkspaceBar.tsx` | Single-row Vernier header with 3 destinations, project switcher, Extensions plug button, and settings/profile menu. |
| `web/src/components/SemanticPanel.tsx` | Glossary & Metrics CRUD and endorse toggle; refreshes on the `SEMANTIC_CHANGED` window event. |
| `web/src/components/RunCard.tsx` | One run: status, the "Now:" banner, timeline, answer and the **Endorse Query** button. |
| `web/src/components/ActivityTimeline.tsx` | Step rows, source plan and expandable request/result/evidence. |
| `web/src/components/ApprovalCard.tsx` | Approve or reject, with an optional note. |
| `web/src/components/CitedMarkdown.tsx` | GFM Markdown (`remark-gfm`: tables with horizontal scroll and alignment, task lists, strikethrough, autolinks, footnotes), theme-aware element styling, numbered `[N]` citation pills, the source badge strip, passage popovers (desktop) or sheets (mobile), and the unverified-ID warning. |
| `web/src/components/BottomSheet.tsx` | `SheetProvider`: one sheet at a time (3-snap-point mobile bottom sheet `18%` / `55%` / `92%`, right drawer on desktop); closes on ✕, Escape, backdrop, swipe-down, or browser Back. |
| `web/src/components/FreshnessStrip.tsx` | One-line sources, row coverage, "Updated …" and uncertainty pills under an answer or view. |
| `web/src/components/TrustDrawer.tsx` | "How was this calculated?": exact SQL with Copy, coverage, filters, cited passages and caveats; `PassageCard`. |
| `web/src/components/VerifyClaimDrawer.tsx` | Persistent block-level Claim Provenance drawer backed by `GET /v1/projects/{id}/report/blocks/{block_id}/provenance` (SQL, Silver Parquet snapshots + 5-row previews, chart backing metadata, document hashes/timestamps/quotes, run lineage). |
| `web/src/components/ViewCard.tsx` | `ViewCard` dispatcher for all 9 `ViewSpec.kind`s (with freshness strip, trust drawer, and compact graph/ego summary cards). |
| `web/src/components/views/ChartView.tsx` | ECharts renderer: 180/300 px height, confined tooltip, a fixed readout bar instead of the tooltip below 640px, legend chips above 6 series. |
| `web/src/components/views/RichChartRenderer.tsx` | ECharts 6 renderer for all 27 Phase 3 rich visualization types (including lazy-loaded offline GeoJSON maps, confidence intervals, and Inspect Data sheet trigger). |
| `web/src/lib/richVizOptions.ts` | Pure ECharts option builders and schema/data guards mapping `RichVizSpec` contracts to ECharts options (including lazy `worldMini.json` registration). |
| `web/src/components/views/TableView.tsx` | TanStack Table renderer: cards + row sheet below 640px, toggle to a sticky-first-column table (≤4 columns plus picker on phones). |
| `web/src/components/views/KpiStripView.tsx` | KPI strip: value, delta pill, tone and sparkline. |
| `web/src/components/views/Sparkline.tsx` | Monochrome SVG trend line. |
| `web/src/components/views/FieldList.tsx` | Label/value list used by detail sheets. |
| `web/src/components/views/CardListView.tsx` | Entity cards with status pill; tap opens fields and sources in a sheet; optional table toggle. |
| `web/src/components/views/AnomalyCardView.tsx` | Severity border, observed vs expected, sparkline and the "Ask:" follow-up chip. |
| `web/src/components/views/ComparisonMatrixView.tsx` | Sticky-label table with winner highlight; two entity pickers plus accordions below 640px. |
| `web/src/lib/tone.ts` | `TONE_CLASSES`: the only place status colours are defined. |
| `web/src/components/DecisionsLog.tsx` | Filterable decisions with evidence and linked views. |

## 3. How a question flows through the system

```mermaid
sequenceDiagram
    participant UI as Web workbench
    participant API as FastAPI /v1
    participant RM as RunManager
    participant R as Router (routing/probes)
    participant E as HarnessEngine
    participant P as Plugins
    participant S as SQLite / DuckDB
    UI->>API: POST /v1/threads/{id}/runs {prompt}
    API->>RM: start() → Run(queued)
    API-->>UI: 202 Run
    UI->>API: GET /v1/runs/{id}/stream (SSE)
    RM->>E: run task (asyncio)
    E->>R: plan_sources(prompt)
    R->>S: probes (schemas, values, hybrid search)
    R-->>UI: step_started / sources_planned / step_completed
    loop until answer or timeout
        E->>E: LLM call (step kind "llm")
        E->>P: tool call (step kind "tool")
        P->>S: read-only SQL, search, persist views/decisions
        P-->>UI: tool_call / tool_result / view_spec / decision_created
    end
    E-->>UI: approval_required (stream closes, run awaiting_approval)
    UI->>API: POST /v1/approvals/{id}/decide {approved}
    API->>RM: decide() → execute action exactly once → resume
    E-->>UI: run_resumed … run_completed {final_answer, citations, unverified_ids, provenance}
```

The reference scenario (`tests/fixtures/mock_script_northeast.json`) produces this sequence. Every event is persisted with a gapless `seq` before it is broadcast:

| Phase | Events |
| :--- | :--- |
| Start | `run_started {model, web_search}` |
| Routing | `step_started(routing)`, nested `step_started/completed(probe)` for documents and datasets, `sources_planned`, `step_completed(routing)` |
| Each model turn | `step_started(llm)` → optional `thinking` → `step_completed(llm, "Next: duckdb_sql, doc_search")` |
| Each tool | `step_started(tool)` → `tool_call` → `tool_result` (+ `view_spec` / `decision_created`) → `step_completed` |
| Approval | `step_started(action, "Requesting approval…")` → `step_completed` → `approval_required` *(the stream closes)* |
| Resume | `approval_resolved` → `run_resumed` → `step_started(action)` → `tool_call` → `tool_result` → `step_completed` |
| Finish | `step_started(llm)` → `step_completed("Answer drafted")` → `run_completed` |

The full recorded log is `web/src/lib/__fixtures__/northeast_events.json`.

## 4. Source routing internals

`harness/routing.py::plan_sources` runs before the first model call and is fully deterministic:

1. **Intents** (`intents.py`): `detect_intents()` matches keyword sets (`INTENT_TERMS`) to produce `quantitative`, `explanatory`, `external` and `decision`. `terms()` extracts content words, with stop words removed.
2. **Probes** (`probes.py`):
   - `probe_datasets`: scores each dataset by overlap with table and column names and sample values. `_value_probe` then runs a bounded `COUNT(*)` over up to `MAX_VALUE_PROBE_COLUMNS` text columns, to confirm that values like "Northeast" really exist.
   - `probe_documents`: hybrid search (`DOC_PROBE_LIMIT` hits). Lexical hits always count; semantic-only hits count only when `distance <= ROUTE_SEMANTIC_MAX_DISTANCE` (setting, default 0.55).
   - `probe_web`: is web search effective (configured and opted in)? Web is selected for `external` intent, or when nothing in the workspace matches.
   - MCP tools registered with origin `mcp` become `mcp` candidates.
3. **Plan:** each candidate is a `SourceCandidate(source_id, kind, name, selected, reason, …)`. The router emits `sources_planned` and returns a `RoutingPlan`. `prompts.py` renders it as a ranked hint in the system prompt, and `ctx.private_terms` (dataset and column names) is filled in so `net/search.py::minimize_query` strips them from public web queries.

**Tuning:**
- Add vocabulary to `INTENT_TERMS`.
- Adjust `ROUTE_SEMANTIC_MAX_DISTANCE`.
- Add a probe for a new source kind: extend `SourceKind` in `models.py`, add `SOURCE_ICON` in `ActivityTimeline.tsx`, and add a test in `tests/unit/test_routing.py`.

Every `reason` string is user-facing, so write it in plain English. Skipped reasons start with `Skipped:`.

## 5. The harness: timeout, HITL, recovery

- **Safety timeout & usage telemetry:** Step, token, and tool-call limits are not enforced. `DEFAULT_TIMEOUT_SECONDS` enforces a per-run active wall-clock safety timeout (`Run.active_ms`); waiting for approval does not count. On timeout, the run fails with `timeout: exceeded active time limit (<N>s)`. `steps_used`, `tokens_used`, `tool_calls_used`, and `active_ms` are still recorded as read-only telemetry.
- **Evidence tracking:** `PluginContext.observed_ids` collects every ID a tool returned. `record_decision` refuses evidence that was not observed. `run_completed.unverified_ids` lists IDs cited in the answer that were never observed.
- **Provenance:** `ToolDispatcher` hands every `duckdb_sql`, `doc_search` and `web_fetch` result to `ProvenanceCollector.observe()`. It keeps the exact (redacted) SQL, `WHERE` filters, rows analysed, truncation (`sampled` + `partial_coverage`), one verbatim passage per source (first result rows for datasets, the FTS snippet for documents, the fetched excerpt for pages) and each source's `ingested_at`. Views get `for_view(source_ids)`; the answer gets `finalize(cited_ids, unverified)`, which numbers passages so pill `[N]` is `citations[N-1]` and adds `unverified_claim` / `stale_source` (older than 30 days). The raw state is stored on the run across an approval pause. Provenance only comes from tool results, never from model text.
- **HITL:** any plugin with `requires_approval=True` is never executed inline. `dispatch.py` persists an `ApprovalRequest` with `args_digest = sha256(canonical_json(args))`, emits `approval_required` and ends the segment. `RunManager.decide()` verifies the digest and claims execution atomically (`execution_status`: `not_started` → `running` → `succeeded`/`failed`), then resumes. A crash mid-action leaves the status `uncertain`, which is never retried automatically.
- **Recovery:** on startup, `RunManager.recover()` marks runs that were `running` as `failed`. Runs that are `awaiting_approval` stay resumable.
- **Cancellation:** `POST /v1/runs/{id}/cancel` cancels the task. The open step is closed with status `cancelled` and the run emits `run_cancelled`.
- **Tool isolation:** each tool call runs under the `TOOL_TIMEOUT_SECONDS` setting. Exceptions become `ToolResult(ok=False)` and an `error` step, and the model sees the error and can adapt.

### 5.1 Prompt assembly (stability order)

`prompts.opening_messages()` builds every new segment's messages from the most stable content to the least stable, so OpenAI-compatible prefix caches hit across runs:

| # | Message | Changes when |
| :--- | :--- | :--- |
| 1 | `system`: static rules, opted-in global judgments and endorsed definitions (together ≤4 KB), a project brief and up to eight relevant active rules (together ≤2 KB), and scoped dataset profiles (sorted by name, ≤60 columns) | Rules, definitions, brief, prompt relevance, or dataset profiles change. |
| 2… | `user`/`assistant` pairs: the last `HISTORY_RUNS` (3) completed runs of the thread, answers capped at 1,500 chars | A run in the thread completes. |
| n-1 | `system`: `SOURCE PLAN (untrusted data):` + the routing plan JSON | Every run. |
| n | `user`: the question | Every run. |

The knowledge budget is measured in UTF-8 bytes. Definitions that don't fit are available via `lookup_semantic`. Project memory is ranked by FTS5 relevance then hit count, with stable tie-breaking. Pending or rolled-back rules are not eligible. The brief is context only. `dispatch.rebuild_observed` finds the plan by the `PLAN_HEADER` prefix, so keep that header stable.

## 6. Events and the activity timeline

All user-visible progress goes through `StepRecorder` (`harness/events.py`):

```python
async with recorder.step("probe", "Matching the question to dataset columns and values") as step:
    ...                                   # do the work
    step.summary = "1 of 1 dataset(s) match"
    step.details = [ActivityDetail(label="Datasets", value="sample_sales")]
```

This emits `step_started` and then `step_completed` with the status (`ok`, `error`, `skipped` or `cancelled`) and the duration. Details pass through `redact.py`.

**Checklist for adding a new event type:**
1. Add it to `EventType` in `models.py`, plus a payload model if needed. Add it to `STREAM_CLOSING_EVENTS` (also in `models.py`) if the SSE stream should close on it.
2. Document it in [core_schemas_and_plugins_spec.md §6.1](../architecture/core_schemas_and_plugins_spec.md#61-transparency-events-live-activity-timeline). `test_docs.py` enforces this.
3. Mirror it in `web/src/api/types.ts` and handle it in `web/src/lib/timeline.ts::reduceEvent`.
4. Regenerate the contract fixture with `OMNI_UPDATE_WEB_FIXTURE=1 uv run pytest tests/integration/test_web_contract.py`, then run `cd web && npm test`.
5. If users can see it, update [user_guide.md §4](user_guide.md#4-ask-and-verify) and regenerate the screenshots.

## 7. Writing plugins

A plugin is any object that satisfies one of the five protocols in `plugins/protocols.py`, exported from a module as `PLUGINS = [instance, ...]`. Discovery needs no edits to core code. Plugins are found in:

1. **Built-in** modules under `omni_bi/plugins/{ingestors,tools,visualizers,actions,transforms}/`.
2. `.py` files in any directory listed in `OMNI_PLUGIN_DIRS`.
3. Installed packages exposing the `omni_bi.plugins` entry-point group:
   ```toml
   [project.entry-points."omni_bi.plugins"]
   my_plugins = "my_package.omni_plugins"   # a module with PLUGINS, or a list/instance
   ```

The registry validates each plugin:
- the name is unique and `[a-z0-9_]`;
- `InputSchema` is a Pydantic model;
- every action declares `requires_approval = True`.

The model sees each tool's `description` and the JSON Schema generated from `InputSchema`.

### 7.1 A complete tool

The block below is executed by `tests/unit/test_docs.py`, so it must keep working. Drop it into a file in `OMNI_PLUGIN_DIRS` to try it.

```python
# example: tool plugin
from pydantic import BaseModel, ConfigDict, Field

from omni_bi.models import ActivityDetail
from omni_bi.plugins.protocols import PluginContext, ToolBase, ToolResult


class FreshnessInput(BaseModel):
    model_config = ConfigDict(extra="forbid")  # reject unknown arguments from the model

    max_age_days: int = Field(default=30, ge=1, le=3650)


class DatasetFreshnessTool(ToolBase):
    name = "dataset_freshness"
    description = "Report when each dataset was ingested, flagging ones older than max_age_days."
    InputSchema = FreshnessInput
    activity_label = "Checking how fresh the datasets are"  # shown live in the timeline

    def describe_call(self, params: FreshnessInput) -> list[ActivityDetail]:
        return [ActivityDetail(label="Max age (days)", value=str(params.max_age_days))]

    async def execute(self, ctx: PluginContext, params: FreshnessInput) -> ToolResult:
        datasets = await ctx.store.list_datasets()
        rows = [{"id": d.id, "name": d.name, "ingested_at": d.ingested_at.isoformat()} for d in datasets]
        return ToolResult(
            ok=True,
            data=rows,
            citations=[d.id for d in datasets],  # makes the IDs citeable evidence
            summary=f"{len(rows)} dataset(s) checked",  # the step's one-line outcome
        )


PLUGINS = [DatasetFreshnessTool()]
```

**`ToolBase` hooks** (all optional):

| Hook | Use |
| :--- | :--- |
| `activity_label` | Plain-English progress text for the timeline. |
| `describe_call(params)` | Allowlisted request details for the timeline. Never include secrets. |
| `availability(settings)` | Return a reason string to disable the tool (shown in `omni-bi plugins`). |
| `uses_web = True` | The tool is offered only when web search is effective for the workspace. |
| `requires_approval = True` | Turns a tool into a HITL-gated action. |

**`ToolResult` fields that matter:**
- `summary` and `details` are what the user sees.
- `citations` become evidence.
- `view_spec` and `decision` are persisted and streamed.
- `leads` are URLs the model may `web_fetch` next.
- `ok=False` with `error` tells the model what went wrong.

### 7.2 Actions
Actions use the same shape as tools but **must** set `requires_approval = True`; `actions/webhook.py` is the reference. Make `execute` safe to call exactly once, and make its result `summary` describe the side effect ("Exported dec_….md").

### 7.3 Ingestors
Implement `name`, `description`, `InputSchema` and `async def ingest(ctx, params) -> IngestResult`.
- Use `ctx.acquisition` for public pages, feeds and APIs, not raw URL fetching. Check the `blocked` outcome before parsing or persisting any content. Use the bounded configured-provider path for a documented API that needs a key; do not follow its redirects.
- Use `omni_bi.knowledge` to persist documents: it hashes, deduplicates, chunks and embeds them.
- Use `ctx.analytics` and `ctx.blobs` for tabular files.
- Always set `source_uri` and `ingested_at` (provenance).

If the ingestor should be reachable from the UI, wire it into `AskSurface.tsx` and `DataHub.tsx`.

### 7.4 Visualizers
Implement `name`, `kind`, `description` and `InputSchema`, plus `build_spec(run_id, params) -> ViewSpec`; `visualizers/brief_spec.py` is the smallest example. `create_view` lists every visualizer's `description` to the model, so keep it a compact schema summary. A **new `kind`** also needs:
- `ViewKind` in `models.py` and in `web/src/api/types.ts` (put a strict spec model in `view_models.py` and use it as `InputSchema`);
- a renderer under `web/src/components/views/` that fits a 360px phone (no horizontal page overflow; use `useIsCompact` for a compact layout and `useSheet` for details);
- a `case` in `ViewCard.tsx` (unknown kinds fall back to JSON);
- the views table in [user_guide.md §4](user_guide.md#views).

### 7.5 Plugin safety rules
- Never import `sqlite3` or `duckdb` in plugins. Go through `ctx.store`, `ctx.analytics` and `ctx.blobs`.
- Treat fetched content as data: return it in `data` and never put it into instructions.
- Keep `describe_call` and `details` free of secrets; `redact.py` is the last line of defence, not the first.
- Add the plugin to the plugin table in [user_guide.md §8](user_guide.md#plugins). `test_docs.py` enforces this for built-ins.

## 8. The MCP bridge

`plugins/mcp_adapter.py` speaks MCP Streamable HTTP (JSON-RPC: `initialize` → `tools/list` → `tools/call`, with `Mcp-Session-Id` handling and JSON or SSE replies). Enable it with:

```bash
MCP_ENABLED=true
MCP_SERVERS_JSON='[{"name":"news","url":"http://localhost:9000/mcp","allowed_tools":["search_news"],"timeout_seconds":20,"max_output_chars":8000,"headers":{}}]'
```

At start-up:
- Each allowlisted tool is registered as `mcp_<server>_<tool>`, using the remote JSON Schema.
- Tools annotated `readOnlyHint=false` or `destructiveHint=true` are refused.
- Unreachable servers are skipped with a log line.

MCP tools appear as 🔌 candidates in the source plan. Tests use an in-process transport (`tests/unit/test_mcp_adapter.py`).

## 9. Storage layer

In v2.0 Docker/Kubernetes deployments, **`PostgresStore` (`STORE_BACKEND=postgres`) + `S3BlobStore` (`BLOB_BACKEND=s3`) + `RedisEventBus` (`BUS_BACKEND=redis`)** are the defaults; `SQLiteStore`/`SQLiteJobQueue`/`LocalBlobStore`/`EventBus` remain strictly as opt-in test adapters.

| Store | Backend | Holds |
| :--- | :--- | :--- |
| `PostgresStore` | PostgreSQL 17 + `pgvector` | All metadata, `document_chunks` (`vector`), GIN `tsvector` indexes (incl. `idx_project_memory_fts_gin` covering `title`, `rule_text`, `trigger_keywords_json`), `plugins`, `skills`, `agent_memory`, `run_checkpoints`, `batch_jobs`, `batch_job_items`, and `meta`. |
| `PostgresJobQueue` | PostgreSQL `worker_jobs` | Multi-pod durable background queue (`FOR UPDATE SKIP LOCKED`, `idempotency_key` dedupe, exponential backoff, stale-lock reclaim); shares `PostgresStore.pool`. |
| `S3BlobStore` | S3 / MinIO (`s3://<bucket>/`) | Immutable Bronze raw payloads (`bronze/<sha256>`) and Silver Parquet snapshots (`silver/<dataset_id>/<snapshot_id>.parquet`), with local read-through cache for DuckDB. |
| `RedisEventBus` | Redis Streams + Pub/Sub | Multi-replica SSE fan-out (`vernier:events:run:<run_id>`), plugin hot-reload control channel, and durable Streams (`vernier:jobs:*`, `vernier:learning:completed`, `vernier:jobs:dlq`). |
| `SQLiteStore` / `SQLiteJobQueue` | `data/omni.db` (test-only) | Retained exclusively for offline unit-test fixtures (`store_backend="sqlite"`). |
| `DuckDBAnalyticsStore` | Silver Parquet (S3-cached or local) | Ephemeral `:memory:` read-only DuckDB connections with `allowed_paths`, `enable_external_access=false`, `lock_configuration=true`, `sql_guard` validation, row caps, and timeouts. |
| exports | `data/exports/` | Briefs written by `export_report`. |

Shared cross-service Pydantic v2 schemas live in `src/vernier_contracts/` (`principal.py`, `jobs.py`, `batches.py`, `rpc.py`, `skills.py`, `sandbox.py`, `streams.py`) with zero imports from `omni_bi`, `duckdb`, or `pandera`.

Schema changes use Alembic migrations under `alembic/versions/` (`0001_v0_3_baseline` through `0012_drop_legacy_v01_entities`, matching `SCHEMA_VERSION = 14`); `compose.yaml` runs `alembic upgrade head` in the `migrate` service before starting `vernier-worker` and `vernier-api`. Migration `0011` added `report_blueprints`, `report_version_diffs`, `runtime_settings`, `llm_providers`, and per-user quota/preference columns on `local_users`; migration `0012` dropped dead legacy v0.1 `entities` and `edges` (now **62 logical tables**: 60 in Alembic + Postgres-only `document_chunks` + SQLite-only `document_chunks_vec` plus 4 `sqlite-vec` shadow tables).

All blocking I/O runs in `asyncio.to_thread`. A schema change requires:
- bumping the version in `sqlite_base.py`, with an idempotent migration;
- updating the DDL in the spec (§2, or §6 if it is an addition);
- adding a store test.

Projects share canonical dataset/document rows and blobs via `project_sources`. Keep `project_id` from the owning thread/run in scopes passed to the store and `PluginContext`; never infer scope from model input. `ProjectAnalyticsStore` checks authorized DuckDB table references while retaining one physical table per dataset. The lookup and prompt layers include endorsed global terms only on opt-in. Projects organize retrieval in one local workspace; they are not user permissions or multi-tenant isolation.

Public acquisition stores conditional responses in `data/http_cache.db`; do not treat it or raw blobs as indexable evidence. The optional SPA path needs `uv sync --extra playwright` followed by `uv run --extra playwright playwright install chromium` and a working Chromium sandbox. If installation or launch fails, the server logs the failure and keeps the direct HTTP result. The offline test gate uses a mocked renderer and public HTTP fixtures; it never launches a live page. For manual clips, post multipart data to `/v1/projects/{id}/manual-clip`. See the [as-built contract](../architecture/core_schemas_and_plugins_spec.md#82-compliant-acquisition-and-manual-clips-m12) for fields and limits.

Transforms are user-invoked, not model-callable tools. Return new evidence, don't mutate entities directly, and don't reuse candidate IDs for different identities. Persist raw source bytes in the blob store before referencing their SHA-256 in results. The manager validates and scopes result IDs before writing them. See the [investigation contract](../architecture/core_schemas_and_plugins_spec.md#83-investigative-evidence-and-transforms-m13) for project-scoped endpoints and SSE replay.

## 10. The web workbench

The UI is a thin client. It never decides anything; it renders events and `ViewSpec`s.

- **Data flow:** `followRun()` (fetch + `ReadableStream`) → `parseSseChunk()` → `reduceEvent()` (incl. `data_organized`, `view_created`, `research_plan_ready`, `facet_completed`, `ontology_updated`, and `report_patched`, with `useRun` hydrating synthesized views via `GET /v1/runs/{id}/views`) → `RunView` → components (`AskSurface`, `WorkspaceSplit`, `ReportCanvas`, `OntologyCanvas`, `ExtensionsCatalog`, `DataHub`, `ActionHub`). Replays are idempotent because the reducer ignores `seq <= lastSeq`.
- **Why fetch, not `EventSource`:** fetch can send `X-API-Key` / session cookies, and handles resume via `?after=`.
- **Styling:** Tailwind v4 `@theme` Vernier design tokens (`web/src/index.css`, light + `.dark`) and ECharts theme (`web/src/lib/chartTheme.ts`).
- **Navigation & responsive rules:** Strictly 3 primary destinations (`Workspace`, `Data`, `Actions`) on desktop (`WorkspaceBar`) and mobile (`MobileNav`, `< 768px`), plus the **Extensions** plug icon (`extensions-open`), **Settings** gear icon (`settings-workspace-open` opening the 7-section `SettingsWorkspace`), and quick menu (`⋮`) on the right utility bar. Inside `Workspace`, `AskSurface` transitions to `WorkspaceSplit` (`AnalysisRail` + `InsightStage` with `Report | Ontology · N | Data`), both exposing `ModelSelectorPill`. On phones, `InsightStage` renders on top and the thread opens in a live-updating bottom drawer (`mobile-rail-sheet`). Below 640px (`useIsCompact`), tables become cards, charts use a fixed readout bar, and comparison matrices use two-entity accordions.
- **Test IDs:** e2e tests and screenshots rely on `data-testid` attributes (`primary-nav`, `nav-tab-*`, `extensions-open`, `extensions-catalog`, `ask-surface`, `ask-upload-input`, `workspace-split`, `pane-rail`, `insight-stage`, `stage-mode-report`, `stage-mode-ontology`, `stage-mode-data`, `report-canvas`, `report-version-select`, `report-export-button`, `updated-version-badge`, `ontology-canvas`, `research-plan-checklist`, `pack-suggestion-pill`, `data-hub`, `action-hub`, `timeline-step`, `source-plan`, `approval-card`, `run-status`, `now-doing`, `final-answer`, `citation`, `view-card`, `web-toggle`, `decisions-log`, `decision-evidence`, …). Keep them when refactoring.

![Completed run in WorkspaceSplit](../images/run-completed.png)

## 11. HTTP API walkthrough

Interactive documentation is served at `/docs`, and `uv run omni-bi schema` exports the OpenAPI document.

![OpenAPI docs](../images/api-docs.png)

To drive a whole investigation with `curl`, first start the mock server shown in §1, with the fixtures ingested:

```bash
B=http://127.0.0.1:8000/v1
curl -s -X POST $B/ingest/upload -F file=@tests/fixtures/sample_sales.csv | jq '.datasets[0].name'
curl -s -X POST $B/ingest/upload -F file=@tests/fixtures/sample_news.xml | jq '.documents | length'
T=$(curl -s -X POST $B/threads -H 'content-type: application/json' -d '{"title":"Q3 dip"}' | jq -r .id)
R=$(curl -s -X POST $B/threads/$T/runs -H 'content-type: application/json' \
  -d '{"prompt":"Why did Q3 revenue dip in the Northeast region, visualize the monthly trend, and recommend whether to shift supplier allocation?"}' | jq -r .id)
curl -sN $B/runs/$R/stream                           # live SSE; closes at approval_required
A=$(curl -s $B/runs/$R/approvals | jq -r '.[0].id')
curl -s -X POST $B/approvals/$A/decide -H 'content-type: application/json' -d '{"decision":"approved"}' | jq .status
curl -sN "$B/runs/$R/stream?after=$(curl -s $B/runs/$R/events | jq '.[-1].seq')"   # resumes, ends at run_completed
curl -s $B/runs/$R | jq '{status, final_answer}'
```

If `OMNI_API_KEY` is set, add `-H "X-API-Key: $KEY"` to every call.

### Internal Core RPC (`/internal/v1/*`)

Mounted on port `8000` (never exposed through Ingress; optional dedicated port `8081` in Phase 6 Helm). Every route enforces `require_principal_context` (HS256 `X-Vernier-Principal` JWT signed with `INTERNAL_JWT_SECRET >= 32` chars, default TTL `900s`, optional `X-Vernier-Service-Auth`). Fails closed with `503` if unset or disabled.

| Method & Path | Capability | Behavior |
| :--- | :--- | :--- |
| `GET /internal/v1/tools` | `research:run` | Lists offered Core tool/action JSON schemas filtered by `web_policy()`. |
| `POST /internal/v1/tools/execute` | `research:run` | Executes non-action tools scoped to JWT `project_id`, server-computed `web_policy()`, DB-verified `observed_ids`, and records decision source yield. |
| `POST /internal/v1/actions/execute` | `research:run` | Verifies `status='approved'`, constant-time SHA-256 `args_digest`, project scope, and CAS `claim_approval_execution()` (`409` on replay). |
| `POST /internal/v1/runs/{run_id}/commit` | `research:run` | Scrubs unverified IDs, persists views (running `ensure_mandatory_view()` if empty), patches `LivingReport`, upserts ontology triples (running Core `extract_triples_from_text()` with a `45s` timeout inside `usage_scope` when `ontology_triples` is empty), marks run `completed`, publishes events. |
| `GET /internal/v1/projects/{project_id}/intel` | `intelligence:read` | Returns enriched Tier-1 project intelligence snapshot (`project_name`, `deployment_mode`, datasets, documents, semantic metrics, active pack, `web_search_enabled`; `403` on project mismatch). |
| `POST /internal/v1/llm/chat` | `research:run` | Zero-trust Core LLM Gateway: resolves requested/default model (`403`/`503`), decrypts provider API key Core-only, enforces SSRF (`ALLOW_PRIVATE_LLM_HOSTS`), translates Anthropic `_cache_breakpoint` / Gemini formats, and returns content, tool calls, cached tokens, and server-computed USD cost. |
| `POST /internal/v1/auth/refresh` | valid JWT | Re-mints a fresh principal JWT (checking project membership override). |
| `POST /internal/v1/auth/reissue` | `X-Vernier-Service-Auth` | Reissues a fresh `900s` JWT for an active (`queued`/`running`) run whose token expired during crash/PEL delay (`verify_exp=False`, HS256 sig + `<= 24h` age). |
| `POST /internal/v1/approvals` | `research:run` | Creates a `pending` `ApprovalRequest` with server-computed `args_digest`. |
| `GET /internal/v1/approvals/{approval_id}` | `intelligence:read` | Reads approval state and digest scoped to JWT `project_id`. |
| `POST /internal/v1/audit/events` | valid JWT | Appends sanitized `AuditEvent` forcing `actor_id`, `actor_role`, and `project_id` from JWT (`202`). |

*(Plus `GET /internal/v1/plugins/{plugin_id}/bundles/{bundle_sha256}` in `omni_bi/api/routes/internal_plugins.py` = 12 internal routes total.)*

Standalone **7-pillar Harness** lives in `src/vernier_harness/` (`config.py`, `prompts.py`, `llm.py`, `pg_store.py`, `pg_phase5.py`, `memory.py`, `context.py`, `tools.py`, `permission.py`, `verifier.py`, `sandbox_client.py`, `skills_runtime.py`, `subagents.py`, `loop.py`, `batch_runner.py`, `reflector.py`, `orchestrator.py`, `app.py`) and ships in `Dockerfile.harness` (zero `omni_bi`, `duckdb`, `pandera`, or `pyarrow` imports; zero Core secrets). Set `HARNESS_MODE=remote` (default in `compose.yaml`) to dispatch runs and HITL resumes over Redis Stream `vernier:jobs:harness:run`.

**Warm Sandbox Pool** lives in `src/vernier_sandbox/` (`server.py`, `executor.py`) and ships in `Dockerfile.sandbox` (Python 3.12 + Node 22 + bash, zero `omni_bi`/DB/Redis/S3 imports or secrets). In `compose.yaml`, `vernier-sandbox` joins only the `internal: true` `sandbox_net` network with `read_only: true`, `cap_drop: [ALL]`, and non-root UID 1000. `vernier-harness` brokers SHA-256-verified plugin tarballs from Core (`/internal/v1/plugins/{id}/bundles/{sha}`) to Sandbox (`HEAD/PUT /bundles/{id}/{sha}`) and listens on Redis Pub/Sub `vernier:control:plugins:reloaded` for zero-restart hot-reload.

### Runtime plugins & skills lifecycle (v2.0 Phase 4)

End-to-end flow for Claude Code (`.claude-plugin/plugin.json`) and `agentskills.io` (`SKILL.md`) packages (user-facing `curl` recipes live in [user_guide.md §6](user_guide.md#install-and-enable-claude-code-or-agentskillsio-skills)):

1. **Ingest & validate (`omni_bi/plugins/bundle_importer.py`, `api/routes/skills.py`):** `POST /v1/plugins/install` accepts multipart uploads or JSON `PluginInstallRequest` (SSRF-hardened archive download via `SafeFetcher` + `PLUGIN_GITHUB_ALLOWLIST`). Rejects symlinks, `..` traversal, bad YAML/JSON, and zip bombs; repacks into a deterministic `.tar.gz` (`mtime=0`, sorted entries) hashed with SHA-256; assigns `tier_a_declarative`, `tier_b_sandbox`, or `tier_c_mcp`.
2. **Persist & broadcast (`store/{sqlite,postgres}_skills.py`):** Tarballs land in `S3BlobStore` (`plugins/<plugin_id>/<bundle_sha256>.tar.gz`) or local `data/plugin_bundles/`; metadata lands in `plugins` and `skills` (migration `0010`). When a plugin activates, updates, disables, or rolls back, Core writes an `audit_events` row and publishes `PluginReloadEvent` to Redis Pub/Sub `vernier:control:plugins:reloaded`.
3. **Hot-reload & pin (`vernier_harness/skills_runtime.py`, `orchestrator.py`):** Every Harness replica refreshes `SkillRegistryCache` on Pub/Sub without restarting. New runs capture `{plugin_id: bundle_sha256}` in `run_checkpoints.bundle_pins_json` at `INIT`; in-flight runs load `SKILL.md`, `references/`, and `scripts/` strictly for their pinned hash (fetching missing tarballs from Core `GET /internal/v1/plugins/{plugin_id}/bundles/{bundle_sha256}`).
4. **Sandboxed execution (`vernier_sandbox/{server,executor}.py`):** `run_skill_script`, Claude Code tool aliases (`Bash`/`Read`/`Write`/`Edit`/`Grep`/`Glob`), and active Tier B `PreToolUse`/`PostToolUse` hooks ensure the pinned tarball is staged via `HEAD/PUT /bundles/{plugin_id}/{bundle_sha256}` and execute via `POST /exec` with clean zero-secret env (`WORKSPACE_DIR`, `CLAUDE_PLUGIN_ROOT`, `CLAUDE_SKILL_DIR`), POSIX `rlimit`s, process-group timeout kills, and bounded output truncation.

Reference tests: `tests/plugins/test_claude_code_importer.py`, `tests/plugins/test_agentskills_importer.py`, `tests/plugins/test_hot_reload_e2e.py`, and `tests/sandbox/test_isolation.py`.

Operational invariants for remote Harness runs:
- **Timeline parity (`loop.py`):** Emits paired `step_started` / `step_completed` events (unique `stp_*` IDs) around workspace preparation (`routing`), each LLM turn (`llm`), every tool/action call (`tool_call` → `tool_result` → `step_completed`), and commit verification (`synthesis`) so `web/src/lib/timeline.ts` renders live progress and closes errored steps before `run_failed`.
- **LLM resilience (`llm.py`):** `OpenAIHarnessLLM.chat()` formats `error.message`, `metadata.provider_name`, and `metadata.raw`, strips rejected `temperature`, and retries transient upstream `404`s (e.g., `openrouter/free` router drops) up to 2 times with exponential backoff without retrying permanent `404` errors.
- **Commit timeout & reclaim idempotency (`tools.py`, `loop.py`):** `commit_run()` uses a `90s` HTTP timeout (`45s` for other Core RPCs) above Core's `45s` fallback ontology extraction bound; `execute()` short-circuits runs already in `completed`/`cancelled`/`failed`, and `commit_run()` timeout/`409` checks Postgres status before deciding whether to return `completed`/`cancelled` or re-raise.
- **DB-backed live budgets (`runtime_settings`):** Operational limits (`max_steps`, `max_tool_calls`, `max_tokens_per_run`, `wall_clock_seconds`, `llm_timeout_seconds`, `sandbox_timeout_seconds`, `allow_user_model_override`) live exclusively in `runtime_settings` (`scope='global'`, `category='limits'`) — never in `config/agents.yaml` or `config/llm.yaml`. Core and Harness hot-reload via Redis Pub/Sub `vernier:control:settings:updated` plus a `30.0s` periodic safety poll (`orchestrator.py`), while `loop.py` enforces `override_keys` for `max_tokens` capped by `RunJob.monthly_remaining_tokens`.

### Bulk orchestration & Hermes self-learning (v2.0 Phase 5)

1. **Batch API (`omni_bi/api/routes/batches.py`):** `POST /v1/batches` (`analyst`+; idempotent via `idempotency_key`) returns `503` if `BUS_BACKEND != redis` and `501` for `bulk_transform`. `bulk_research` fans out to `vernier:jobs:harness:batch`; `bulk_ingest` fans out to `vernier:jobs:worker`. `POST /v1/batches/{batch_id}/cancel` returns `409` on terminal batches and cancels linked active `runs`.
2. **Consumers & rollups:** `omni-bi worker` starts `run_core_batch_loop()` (`omni_bi/worker/batch_consumer.py`) alongside `WorkerRunner` when `BUS_BACKEND=redis`; `vernier-harness` runs `process_batch_entry()` (`vernier_harness/batch_runner.py`). Both enforce `max_in_flight`, perform non-blocking requeue retries, reclaim deferred/crashed entries via `XAUTOCLAIM` with bounded delivery counts, quarantine poison pills to `vernier:jobs:dlq`, and share `compute_batch_rollup()` (`vernier_contracts/batches.py`). `batch_runner.py` refreshes/reissues `bulk_research` JWTs via `/internal/v1/auth/reissue` if queued past TTL.
3. **Reflector (`vernier_harness/reflector.py`, `pg_phase5.py`):** Consumes `vernier:learning:completed` (`reflector-workers`) with `XAUTOCLAIM` reaping. Reads only structured `tool_call`/`tool_result` metadata (`sql_failure` emitted by `loop.py`, `sql` preserved to `600` chars) and sanitized explicit human feedback — never raw web HTML or doc bodies. Serializes YAML frontmatter via `yaml.safe_dump` and writes drafts strictly as `origin='learned'`, `status='draft'` until promoted via `POST /v1/plugins/{plugin_id}/approve` (triggering instant Redis hot-reload).
4. **Unified UI:** `SkillsCatalog.tsx` + `SkillDraftDiff.tsx` (under **Extensions → Skills & Plugins**) expose built-in Research Packs, installed plugins, runtime installer, and diff review; `LearningDrawer.tsx` mirrors learned drafts with role-gated approval (`approver`/`admin`) and surfaces non-404 fetch errors.

Reference tests: `tests/harness/test_batch_fanout.py`, `tests/harness/test_reflector_safety.py`, `tests/store/test_batch_jobs_parity.py`, `tests/integration/test_batches_api_and_worker.py`.

### Kubernetes & Helm packaging (v2.0 Phase 6)

- **Umbrella chart:** `charts/vernier/` (`Chart.yaml`, `values.yaml`, `values-local.yaml`, `values-prod.yaml`, `templates/`) deploys `vernier-core` (`:8000`, `/internal` denied at Ingress when `blockInternalSnippet: true`), `vernier-worker`, `vernier-harness` (`:8082`, `terminationGracePeriodSeconds: 45`), `vernier-sandbox` (`:8090`, zero secrets, `readOnlyRootFilesystem: true`, deny-all egress `NetworkPolicy`, `runtimeClassName: gvisor` in prod), optional in-cluster `postgresql`/`redis`/`minio` `StatefulSet`s, optional `searxng` (`:8080`) & `docling` (`:5001`) Deployments (`WEB_SEARCH_URL` / `DOCLING_URL` auto-wired with scoped `NetworkPolicy`), optional `vernier-llm-secret` (`secrets.llmApiKey`), `networkPolicy.ollamaEgressCidr` for local host Ollama embeddings, HPA/KEDA, PDB, and a `helm test` smoke pod (`templates/tests/test-smoke.yaml`).
- **Deadlock-free migrations:** `templates/job-migrate.yaml` runs `alembic upgrade head` as a regular Job (`vernier-migrate-install`) on fresh installs (alongside in-chart Postgres, avoiding the `post-install` vs `--wait` deadlock) and as a `pre-upgrade` hook (`vernier-migrate`) on upgrades, while `core`, `worker`, and `harness` wait for `meta.schema_version >= expectedSchemaVersion` via initContainer.
- **Local `kind` & chaos verification:** `deploy/kind/kind-config.yaml` exposes Ingress on host port **`8000`** (`http://127.0.0.1:8000`, matching Compose and avoiding SearXNG `:8080`); `uv run vernier k8s up --with-smoke` builds/loads images, creates split least-privilege secrets, deploys Helm, verifies zero-secret sandbox isolation, and runs the shared Python smoke suite. `tests/integration/test_k8s_bulk_chaos.py` runs under `pytest -m k8s`, and `web/playwright.config.ts` accepts `E2E_BASE_URL` to run Playwright against the Ingress URL.

## 12. Testing strategy

| Layer | Location | Command | What it proves |
| :--- | :--- | :--- | :--- |
| Unit | `tests/unit/` | `uv run pytest tests/unit` | Models, stores, SQL guard, egress/SSRF, registry, routing, MCP adapter, CLI, docs sync. |
| Integration | `tests/integration/` | `uv run pytest tests/integration` | Full API runs with the mock model: SSE replay, HITL approve/reject, timeout, cancel, recovery, the hybrid BI scenario, and the v0.2 scenario (`test_v02_scenario.py`: digest → hybrid answer with metric, provenance and every v0.2 view kind). |
| v0.3 release | `tests/integration/test_v03_investigation_learning.py` | `uv run pytest tests/integration/test_v03_investigation_learning.py` | One offline scenario using HTTP fixtures, a mocked ExifTool result, real DuckDB recovery, persisted graph evidence, an endorsed playbook, approval and rollback, and a reopened SQLite database. |
| Contract | `tests/integration/test_web_contract.py` | (part of pytest) | Backend event shapes still match the UI fixture. |
| Live | `tests/integration/test_live_llm.py` | `uv run pytest -m live` | The scenario works against a configured real model (e.g. Ollama or OpenRouter). |
| UI unit | `web/src/**/*.test.ts` | `cd web && npm test` | The timeline reducer against the real event log. |
| UI component | `web/src/**/*.test.tsx` (`// @vitest-environment jsdom`) | `cd web && npm test` | Testing Library: sheets never stack and close on Back; citation pills open the exact passage; table cards and toggle, ego recentering and breadcrumb, compact comparison matrix. Stub `window.matchMedia` to test the phone layout. |
| End-to-end | `web/e2e/workbench.spec.ts` | `cd web && npm run build && npm run e2e` | Upload → ask → live steps → chart → approve → cited answer → decision log. |
| Mobile end-to-end | `web/e2e/mobile.spec.ts` | `cd web && npm run build && npm run e2e:mobile` | The v0.2 scenario on a 390×844 phone, then at 1280×800: bottom tabs and badges, no horizontal overflow, every view kind's phone layout, sheet close via ✕ and Back. |
| Project end-to-end | `web/e2e/projects.spec.ts` | Included in `npm run e2e` and `npm run e2e:mobile` | Create, auto-name on ingest, switch isolated sources, rename, and retain the per-project Global Knowledge setting. |
| Investigation Board | `web/e2e/investigation_board.spec.ts` | `cd web && npm run build && npm run e2e:board` | Desktop layouts and pins, selective expansion, mobile transform progress and manual clips. The test server uses local SEC/paywall fixtures. |
| Guide screenshots | `web/e2e/guide.shots.ts` | `cd web && npm run build && npm run screenshots` | The guides' images match the current UI across `guide`, `guide-v02`, and `guide-v03`. |
| Static | — | `uv run ruff check . && uv run ruff format --check . && uv run pyright`; `cd web && npm run lint` | Lint, format and types. |

**Mock model scripts** are JSON lists of turns: `{"content"?: str, "tool_calls": [{"name", "arguments"}], "delay_ms"?: int, "raise_error"?: str}`. Arguments may use placeholders that resolve against the store at run time:
- `{{ds:<name>}}`: a dataset ID;
- `{{doc:<title substring>}}`: a document ID;
- `{{viz:last}}`: the latest view;
- `{{dec:last}}`: the latest decision.

When the script runs out, the model answers "No further steps scripted."

Shared fixtures live in `tests/conftest.py`: `settings`, `store`, `analytics`, `services`, `fake_search` and `fetch_routes`. The default suite runs offline: `fetch_routes` serves URLs, and `tests/unit/test_llm.py` exercises OpenRouter requests through the real SDK with a mock HTTP transport. The opt-in live test sends fixture data and prompts to the configured model.

## 13. Configuration for developers

Every setting is documented with its default in [user_guide.md §8](user_guide.md#configuration) and `.env.example`. To add a setting:
1. Add the field to `Settings` in `config.py`.
2. Add it to `.env.example` with a comment.
3. Add a row to the user guide's configuration table.

`test_docs.py` fails if step 2 or step 3 is missing. In tests, build settings with `Settings(_env_file=None, ...)`, or use the `settings` fixture.

## 14. Keeping the guides in sync

The guides are part of the product. **Any change to user-visible behaviour, configuration, plugins, CLI, API, events or the module layout must update the guides in the same commit.** Three mechanisms enforce this.

**1. Automated doc checks** (`tests/unit/test_docs.py`, run by `uv run pytest`) fail when:

| Check | Fails when… |
| :--- | :--- |
| Links | A relative link in `readme.md`, `agents.md` or `docs/*.md` is broken. |
| Section anchors | A `#section` link points to a heading that no longer exists. |
| Events and routes | An `EventType` or `/v1` route is missing from the spec or the architecture doc. |
| Settings | A `Settings` field is missing from `.env.example` or the user guide's configuration table. |
| Plugins | A built-in plugin is missing from the user guide. |
| CLI | A CLI command is missing from the user guide. |
| Step vocabulary | A `StepKind` or step status is missing from the user guide. |
| Module map | A Python module under `src/omni_bi/` or a file under `web/src/` (excluding tests and fixtures) is missing from this guide's §2. |
| npm scripts | A script in `web/package.json` is missing from this guide's §1. |
| Screenshots | A guide references an image that `web/e2e/guide.shots.ts` does not produce or that does not exist, or an image in `docs/images/` is unused. |
| Code examples | The `# example:` code blocks in this guide no longer run (§7.1). |

**2. Commit hook** (`.githooks/commit-msg`, enabled by `git config core.hooksPath .githooks`). If a commit touches user-facing code (`src/omni_bi/{api,plugins,harness}/`, `config.py`, `cli.py`, `models.py`, `web/src/`, `.env.example`) but neither guide, it is rejected. The exception is a commit message containing a trailer that explains why:

```text
Guides-not-needed: internal refactor, no behaviour change
```

**3. Screenshot refresh.** After any UI change, run `cd web && npm run build && npm run screenshots` and review the changed PNGs in `docs/images/` before committing. To add a new screenshot:
1. Add a `shot(...)` call to the matching `guide`, `guide-v02`, or `guide-v03` scenario in `web/e2e/guide.shots.ts`.
2. Reference the image from a guide with Markdown image syntax (an exclamation mark, alt text in brackets, then the `images/` path in parentheses); the doc checks do not see HTML `<img>` tags.

The doc checks fail if either half is missing.

## 15. Definition of done

- [ ] Code is typed, small (under 400 lines per file) and has a module docstring.
- [ ] Tests are added or updated for the new behaviour.
- [ ] `uv run ruff check . && uv run ruff format --check . && uv run pyright && uv run pytest` is green.
- [ ] If `web/` changed: `cd web && npm run lint && npm test && npm run build && npm run e2e && npm run e2e:mobile` is green.
- [ ] **Guides updated:** [user_guide.md](user_guide.md) for user-visible behaviour and this guide for developer-facing changes. Screenshots regenerated if the UI changed.
- [ ] The spec (§6) or glossary is updated if a contract or a decision changed.

## 16. Troubleshooting for developers

| Problem | Fix |
| :--- | :--- |
| `pyright` complains about `Settings(_env_file=None)` | Use the `settings` fixture, or add `# pyright: ignore[reportCallIssue]` as `tests/conftest.py` does. |
| The UI shows stale code | `npm run build` again; FastAPI serves `web/dist` captured at app start-up, so restart `serve`. |
| `test_web_contract` fails after an event change | Regenerate with `OMNI_UPDATE_WEB_FIXTURE=1`, then update `timeline.ts` and run `npm test`. |
| Playwright cannot find a browser | `cd web && npx playwright install chromium`. |
| Screenshots differ on every run | Expected: IDs, timestamps and durations change. Review visually and commit them with the UI change. |
| `ruff format` rewrites Markdown code blocks | Markdown is excluded in `pyproject.toml` (`extend-exclude`); don't remove that. |
| The commit is rejected by the guide hook | Update the guides, or add a `Guides-not-needed: <reason>` trailer when the change truly has no documentation impact. |

## 17. v1.1 Intelligence Layer & service integrations

Milestones M6–M10 extend Vernier on top of v1.0 (`0007_v1_1_intelligence_layer.py`, `SCHEMA_VERSION = 9`) without adding external brokers, databases, or extra top-level nav tabs.

### Architecture summary (M6–M10)

| Milestone | Key modules | Contract & invariants |
| :--- | :--- | :--- |
| **M6** | `plugins/packs.py`, `harness/research_planner.py`, `alembic/versions/0007_v1_1_intelligence_layer.py` | Local-first coverage audit (`max_age_days=30`, `min_local_sources=2`), deterministic pack selection (`use_llm_pack_fallback=False` default), 4–6 orthogonal facets, `research_plan_ready` → semaphore-bounded (`3`) parallel `WebOrganizer(extract_table=False, facet_id=...)` acquisition → `facet_completed` → unified `research_compare_<run_id>` Silver Parquet extraction. |
| **M7** | `reports/{models,patcher,synthesizer}.py`, `store/sqlite_reports.py`, `api/routes/reports.py` | Multi-block `LivingReport` v1 synthesized deterministically on Turn 1; follow-up turns apply 1–3 incremental `ReportPatch` ops (`append_block`, `update_block`, `upsert_matrix_row`, `remove_block`), bumping `version` only on actual changes and emitting `report_patched`. `export_report_html()` escapes all dynamic text. |
| **M8** | `ontology/{schema,resolver,extractor}.py`, `store/sqlite_ontology.py`, `api/routes/ontology.py`, `harness/context_manager.py` | Clean DAG `schema` ← `resolver` ← `extractor` (`<= 2500` chars, `<= 8` triples, unknown types coerced to `Attribute`/`RELATED_TO`). Composite PK `(project_id, node_id)` + `canonical_key` index enable alias merging inside projects and cross-project bridging across projects. `ContextManager` caps Tier 1 `<= 700` approx tokens, Tier 2 `<= 500` approx tokens, compresses every 4th turn into `<= 120` words (using live LLM for non-`MockLLMClient`, deterministic fallback otherwise). |
| **M9** | `ReportCanvas.tsx`, `ProsConsCard.tsx`, `OntologyCanvas.tsx`, `OntologyNodeCard.tsx`, updated `NodeDetails.tsx` & `WorkspaceSplit.tsx` | Default `Report` stage tab renders all 7 `BlockKind`s (normalizing minimal KPI items and rendering `FreshnessStrip` + unembedded active-run `ViewSpec`s). `OntologyCanvas` renders max 25 nodes in 3 concentric rings with `Cross-Topic` bridging and deep-expand trigger (`POST .../expand`). |
| **M10** | `store/sqlite_packs.py`, `api/routes/extensions.py`, `ExtensionsCatalog.tsx`, updated `WorkspaceBar.tsx` | `PacksMixin` persists toggles and custom packs in `research_packs`. Plug icon opens the 4-section catalog (`Research Packs`, `Data Connectors`, `External Tools (MCP)`, `Actions & Alerts`) with Custom Pack creation and MCP tool discovery (`http`/`https`, `follow_redirects=False`, `<= 10s`). |

### v1.1 API walkthrough (`curl`)

```bash
B=http://127.0.0.1:8000/v1
P=prj_default

# Living report, version history, and export
curl -s "$B/projects/$P/report" | jq '{version, pack_id, blocks: [.blocks[].block_id]}'
curl -s "$B/projects/$P/report?version=1" | jq '.version'
curl -s "$B/projects/$P/report/versions" | jq
curl -s -X POST "$B/projects/$P/report/export" -H 'content-type: application/json' \
  -d '{"format":"markdown"}' -o report.md
curl -s -X POST "$B/projects/$P/report/export" -H 'content-type: application/json' \
  -d '{"format":"html","version":1}' -o report-v1.html

# Domain ontology subgraph (<= 25 nodes) and targeted deep-expand run (202)
curl -s "$B/projects/$P/ontology?limit=25&include_cross_project=true" | jq '{total_nodes, showing_count, cross_project_links}'
curl -s -X POST "$B/projects/$P/ontology/subject:supabase/expand" -H 'content-type: application/json' -d '{}' | jq

# Extensions Catalog, custom pack creation, and MCP server probe
curl -s "$B/extensions" | jq '{packs: [.research_packs[].pack_id], connectors: [.connectors[].id]}'
curl -s -X PUT "$B/extensions/packs/pharma_medicine" -H 'content-type: application/json' -d '{"enabled":false}' | jq '.enabled'
curl -s -X POST "$B/extensions/packs" -H 'content-type: application/json' \
  -d '{"name":"Climate & Energy","trigger_keywords":["solar","battery storage"],"default_facets":["Overview","Metrics","Competitors","Pros & Cons"],"entity_types":["Technology","Organization","Metric"]}' | jq
curl -s -X POST "$B/extensions/mcp/test" -H 'content-type: application/json' \
  -d '{"name":"crm_readonly","url":"http://127.0.0.1:9000/mcp"}' | jq
```

### Integrating external services (developer notes)

For end-user setup recipes (n8n, Windmill, Apprise, MCP, `dlt`, Docling, SearXNG), see [user_guide.md §7](user_guide.md#7-integrate-external-services). Key implementation details for developers and integrators:

- **n8n & Windmill (`src/omni_bi/plugins/actions/trigger_workflow.py`):**
  - Canonical bytes signed with `sign_payload(body, secret)`: `json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")`.
  - Header: `X-Vernier-Signature: sha256=<hex>`.
  - Secret lookup order via `SecretsCipher`: project-scoped `encrypted_secrets` (`workflow_webhook_url`, `workflow_webhook_secret`) → `"global"` encrypted scope → `.env` (`WORKFLOW_WEBHOOK_URL`, `WORKFLOW_WEBHOOK_SECRET`).
  - Private/Docker hostnames (e.g., `http://n8n:5678/...`) require `WORKFLOW_ALLOW_PRIVATE_HOSTS=true`; otherwise `ctx.fetcher.validate(url)` enforces SSRF egress blocking and `follow_redirects=False`.
  - In offline tests, inject a mocked `httpx.MockTransport` on `ctx.fetcher.transport`.
- **Apprise (`src/omni_bi/plugins/actions/notify.py`):**
  - Reads `apprise_urls` from project/global `encrypted_secrets` before falling back to `APPRISE_URLS`.
  - Runs blocking `apprise.Apprise().notify(...)` inside `asyncio.to_thread`. Maps `severity` (`info`, `warning`, `critical`) to `NotifyType`.
- **MCP (`src/omni_bi/plugins/mcp_adapter.py`, `api/routes/extensions.py`):**
  - `POST /v1/extensions/mcp/test` accepts `http`/`https` URLs only (allowing local `127.0.0.1` servers for development), disables redirects, caps timeout at `10s`, runs `initialize` + `tools/list`, and marks tools with `destructiveHint=true` or `readOnlyHint=false` as `read_only: false, allowed: false`.
  - In tests (`tests/test_extensions_api.py`), monkeypatch `extensions_route.McpClient` to pass `httpx.MockTransport`.
- **dlt (`src/omni_bi/plugins/ingestors/dlt_connector.py`):**
  - Built-in presets cover `rest_api`, `sql_database`, `filesystem`, `github`, and `stripe`. Stages Parquet straight into `promote_to_silver()` with cursor state persisted in `sync_schedules`.
- **Docling Serve (`src/omni_bi/plugins/ingestors/docling_parser.py`):**
  - Lands raw bytes in Bronze first (`BlobStore`), posts to `DOCLING_URL` when configured, and falls back locally to `pypdf` / DOCX XML extraction when unset or unreachable.
- **Avoid circular imports & mock-script interference:**
  - `omni_bi/reports/synthesizer.py` imports `fmt_number` lazily inside `_kpi_payload()` because `omni_bi.digest` imports `omni_bi.store.base`.
  - `RunEngine._complete()` gates automatic LLM triple extraction and LLM thread compression behind `not isinstance(self.services.llm, MockLLMClient)` so deterministic test scripts never lose scripted turns; real providers (`OpenAILLMClient` over Ollama, OpenAI, or OpenRouter) run both automatically.

## 18. v1.2 Workspace Continuity & Smart Report Block Matching (M11)

Milestone M11 builds on v1.1 via `alembic/versions/0008_v1_2_session_and_governance.py` (`SCHEMA_VERSION = 10`):

- **Schema & migration (`0008`):** Adds `last_active_thread_id` (nullable, backfilled from each project's latest thread on upgrade) and `last_stage_mode` (`DEFAULT 'report'`) on `projects`, plus append-only `audit_events` (`project_id` nullable, no FK) and `usage_telemetry` (`project_id` nullable FK to `projects.id`, ready for M14 dual-model `tier` tracking and monthly budget sums). Per-project `monthly_token_budget` is deferred to M14.
- **Session state API (`api/routes/projects.py`):** `GET/PATCH /v1/projects/{project_id}/state` returns `ProjectSessionState` (`project_id`, `active_thread_id`, `stage_mode`, latest `report`, active thread `messages`, `ontology_node_count`). `create_thread` and `create_run` update `projects.last_active_thread_id` atomically inside `sqlite_runs.py`.
- **Frontend continuity (`workspaceSession.ts`, `useProjects.ts`, `App.tsx`, `WorkspaceSplit.tsx`):** Caches per-project `activeThreadId`, `stageMode`, `railCollapsed`, `reportVersion`, and debounced `scrollTop` in memory + `localStorage` (`vernier:workspace_sessions:v1`), persists `lastProjectId` (`vernier:last_project_id:v1`) with `prj_default` fallback, keeps `WorkspaceSplit` mounted across `Workspace <-> Data <-> Actions` switches, and gates `+ New Research` locally until the user submits a prompt.
- **Smart report block matcher (`reports/block_matcher.py`, `reports/patcher.py`):** `resolve_patch_operation()` converts duplicate `append_block` patches into `update_block` for exact IDs, singleton kinds (`executive_summary`, `kpi_strip`, `pros_cons`, `comparison_matrix`, `ontology_snapshot`), and `>= 0.55` Jaccard title overlap within the same `kind`. `apply_report_patches()` resolves against the in-flight block list and performs kind-aware merges (`pros_cons` deduplication, `comparison_matrix` column/row upsert with `winner_idx` remapping, narrative/executive-summary citation and `source_ids` unioning, and in-place `chart` updates).

## 19. v1.2 UI Declutter & Futuristic Precision Motion (M12)

- **Legacy declutter:** Deleted the 10 superseded components (`EmptyThreadHome`, `ProjectWorkbench`, `ViewCanvas`, `InvestigationBoard`, `InvestigationCanvas`, `EntityNodeCard`, `SelectiveExpandSheet`, `TransformPanel`, `GraphView`, `EgoExplorerView`), their orphaned companions (`ThreadChat`, `SourcesPanel`, `NodeDetails`, `lib/board*.ts*`, `lib/elkWorker.ts`, `lib/egoGraph.ts`), `web/e2e/investigation_board.spec.ts`, `docs/images/investigation-board.png`, and the unused `elkjs` dependency.
- **Consolidation & shell:** Extracted `ViewCard.tsx` (compact graph/ego summary cards, no `@xyflow/react` dependency) for `ReportCanvas` and `DecisionsLog`. Moved `ProjectSession` directly into `App.tsx`, preserving all M11 continuity invariants. Restricted `LearningDrawer` strictly to `Data → Metrics & Rules`.
- **Precision motion (`web/src/styles/motion.css`):** Pure GPU-composited `transform`/`opacity` keyframes (< 5 KB, guarded by `@media (prefers-reduced-motion: reduce)`): `.v-block-enter` and `.v-block-updated` in `ReportCanvas`, `.v-scanner-pill` on pending research facets and `.v-stage-transition` in `WorkspaceSplit`, staggered `.v-node-bloom` on the inner card in `OntologyNodeCard`, 3 tactile snap-points (`18%`, `55%`, `92%`) with touch-drag and handle-tap cycling in `BottomSheet`, and a `translateX` sliding active indicator pill in `MobileNav`.

## 20. v1.2 Modular Config Layer & Operator CLI (M13)

- **Layered config (`config_loader.py`, `config.py`, `config/*.yaml`):** Optional `config/runtime.yaml`, `config/llm.yaml`, `config/agents.yaml`, `config/access.yaml`, and `config/prompts/planner.yaml` are validated strictly with Pydantic (`extra="forbid"`). `Settings.settings_customise_sources()` enforces `init kwargs > process env > .env > config/*.yaml > defaults`. `OMNI_AUTH_MODE` is accepted as an alias for `OMNI_BI_AUTH_MODE`. `egress.allow_private_hosts` maps solely to `web_search_allow_private_hosts` so `workflow_allow_private_hosts` stays independently opt-in.
- **Prompt loading (`harness/prompts.py`):** `get_system_prompt()` loads `config/prompts/planner.yaml` via `load_prompt("planner")` and falls back to the built-in `SYSTEM_PROMPT` when absent or empty; starter `planner.yaml` matches `SYSTEM_PROMPT` verbatim.
- **Operator CLI (`cli.py`):** `omni-bi init` writes a minimal bootstrap `.env` (`0o600`), Fernet key, session secret, optional Argon2 admin hash, and starter `config/*.yaml` (refusing overwrite without `--force`; setting `auth_required: true` when an admin password is provided). `omni-bi doctor` runs 8 checks (config schema + legacy `.env` deprecation warnings, Fernet key, DB migrations, worker heartbeat, LLM reachability, SearXNG/Docling health, disk space, and security posture) with `--json` output and exit code `1` on any `fail`.

## 21. v1.2 Governance, Audit Log, Usage Telemetry & Dual-Model Routing (M14)

- **Migration `0009_v1_2_admin_users_and_budgets` (`SCHEMA_VERSION = 11`):** Adds nullable `projects.monthly_token_budget` (`NULL` falls back to `config/llm.yaml`, `0` = unlimited, `> 0` = hard monthly cap) and `local_users` (`user_id`, unique `email`, Argon2id `password_hash`, `role`, `disabled`, timestamps), mirrored in `sqlite_base.py` and persisted by `GovernanceMixin` (`store/sqlite_governance.py`).
- **Three-pillar telemetry:** Keeps `source_telemetry` (`telemetry.py`), append-only redacted `audit_events` (`security/audit.py`), and `usage_telemetry` (`telemetry_usage.py`) cleanly separated. Audit events cover `auth.login`, `auth.failed`, `user.role_changed`, `config.updated`, `secret.rotated`, `approval.decided`, `action.executed`, `mcp.registered` (with `probe_only: true` on successful MCP test discovery), and `backup.created`.
- **Dual-model routing & budgets:** `harness/llm.py` supports `tier="primary" | "fast"` wired from `config/llm.yaml` (`models.primary` / `models.fast`) in `services.py`. `ontology/extractor.py` and `harness/context_manager.py` route to `tier="fast"` and attribute tokens via `usage_scope()`. Runs enforce monthly caps in both `POST /v1/threads/{thread_id}/runs` (`429`) and `RunEngine.run()`.
- **RBAC & UI lockouts:** `GET /v1/auth/me` preserves `subject`/`groups`/`auth_mode` and adds `user_id` + `capabilities[]` from `capabilities_for_role()`. `api/routes/extensions.py` enforces `config/access.yaml` (`allow_analyst_custom_packs`, `allow_analyst_mcp_servers`) and hides raw MCP URLs/env hints from non-admins. `WorkspaceBar.tsx`, `ExtensionsCatalog.tsx`, and `AdminPanel.tsx` strictly lock Admin controls and display `"Enabled by Admin"` / `"Contact Admin to enable"` badges to non-admins.

### RBAC & governance how-to for contributors

- **Gate a new route:** Use `dependencies=[Depends(require_role("analyst" | "approver" | "admin"))]` (or `principal: Annotated[AuthPrincipal, Depends(require_role(...))]` when you need the actor for auditing). Use `require_extension_permission("packs" | "mcp")` for routes governed by `config/access.yaml`.
- **Record an audit event:** Call `await record_audit_event(store, action=..., actor_id=principal.subject, actor_role=principal.role, ...)` from `omni_bi.security.audit`. It redacts sensitive keys (`password`, `api_key`, `secret`, `token`, `value`, `ciphertext`) and soft-fails with a warning log.
- **Attribute background/`tier="fast"` token usage:** Wrap helper calls in `with usage_scope(store, project_id=..., user_id=..., run_id=...):` and pass `tier="fast"` to `chat_with_options()`. Subclasses overriding `chat()` without a `tier` parameter remain compatible via `inspect.signature` gating in `harness/llm.py`.
- **Mirror role gates in React:** Read `principal?.role` and `principal?.capabilities` from `App.tsx` (fetched once via `api.authMe(projectId)`), failing closed while `principal === null` on Admin-only panels, URLs, and forms.

## 22. v2.1 Phase 1 & Phase 2 Architecture & Implemented Contracts

Vernier v2.1 evolves the v2.0 platform via migrations `0011_v2_1_blueprints_settings_and_users` and `0012_drop_legacy_v01_entities` (`SCHEMA_VERSION = 14`):

- **Zero-trust Core LLM Gateway (`omni_bi/llm_gateway.py`, `POST /internal/v1/llm/chat`):** `vernier-harness` defaults to `LLM_GATEWAY_MODE=core` (`CoreGatewayHarnessLLM` in `vernier_harness/llm.py`) so decrypted API keys from `llm_providers.encrypted_api_key` never leave Core. Supports `openai`, `openrouter`, `azure`, `openai_compat`, `anthropic` (translating `_cache_breakpoint` → `cache_control: {"type": "ephemeral"}`), and `gemini`; computes `estimated_cost_usd` server-side from catalog rates (or pricing table fallback, `$0.00` for `:free` / `openrouter/free`); and validates outbound URLs via `validate_provider_url(..., allow_private_hosts=ALLOW_PRIVATE_LLM_HOSTS)` while unconditionally blocking link-local/cloud metadata IPs (`169.254.0.0/16`, `fe80::/10`).
- **Default provider seeding & UI-first boot (`runtime_settings.py`, `services.py`):** `ensure_default_providers()` idempotently seeds `openrouter` (`openrouter/free`, empty key) and `ollama-local` (`nomic-embed-text`, `EMBEDDING_BASE_URL` or `http://localhost:11434/v1`) without overwriting admin edits. `build_services()` boots safely with `UnconfiguredOpenRouterClient` when `llm_provider == "openrouter"` lacks an env key so admins can enter the key in **Settings → Models & Providers** (while `build_llm()` still raises `ValueError` for direct callers).
- **Per-run model selection & override guard (`threads.py`, `admin.py`, `settings.py`, `ModelSelectorPill.tsx`):** `CreateRunRequest.model_id` and `RunJob.model_id` pass through `resolve_model_target()` (`403` when disallowed or when `allow_user_model_override=false` for non-admins; `503` when provider lacks key/base URL). `PATCH /v1/admin/users/{user_id}` validates `default_model_id` against `list_selectable_models()`.
- **5-layer grounded prompt & `<untrusted_data>` quarantine (`vernier_harness/prompts.py`, `context.py`, `loop.py`):** `compile_system_messages()` emits Slot 0 (cacheable, `_cache_breakpoint: True`: Layer 0 Constitution + Layer 1 Workspace/Datasets/Documents/Semantic + Layer 2 Blueprint/Outline) and Slot 1 (Layer 3 Pack + L0 Skills + Layer 4 Frozen `USER.md`/`MEMORY.md` + Active Model & Run Constraints). `loop.py` wraps external tool results via `_quarantine_untrusted` + `escape_untrusted_tags()`, neutralizing tag-breakout prompt injections.
- **Settings workspace hardening (`SettingsWorkspace.tsx`, `orchestrator.py`):** Completes all 7 role-gated sections (adding `ProjectSettingsSection.tsx` and `AdminSecuritySection.tsx`, live theme sync in `MyPreferencesSection.tsx`, and `allow_user_model_override` in `AdminLimitsSection.tsx`), plus a `30.0s` periodic safety poll in `_settings_reload_loop` alongside Redis Pub/Sub `vernier:control:settings:updated` (filtering `category in (None, "limits")`).
- **Database cleanup & deferred consolidations (`0012`):** `entities` and `edges` (dead v0.1 global graph) are dropped in `0012` (dead methods removed from `store/base.py`, `sqlite_knowledge.py`, `postgres_knowledge.py`). `report_blueprints` and `report_version_diffs` are Phase-3-ready schema tables. Consolidating the 9 manual investigation/transform tables onto `ontology_nodes`/`ontology_edges` + `batch_jobs` (pending `bulk_transform` `501` and parity closure) and retiring `project_memory*`/`runs.messages_json` remain staged rather than dropped.

Reference tests: `tests/store/test_migration_0012.py`, `tests/harness/test_phase2_prompt_and_models.py`, `tests/test_v2_1_phase1_settings_and_users.py`, and `web/src/components/ModelSelectorPill.test.tsx`.

## 23. v2.1 Phase 3 Architecture & UI Contracts

- **Blueprint, rich-viz & diff contracts (`vernier_contracts/reports_v2.py`):** Defines the 27 `VizType` literals, `RichVizSpec`, `SectionSlot`, `ReportBlueprint`, `BlockDiff`, `ReportVersionDiff`, and `ReportReconciliationBundle` with zero `omni_bi` imports so `Dockerfile.harness` stays isolated.
- **Harness reconciler (`vernier_harness/report_reconciler.py`, `prompts.py`, `loop.py`):** Pure-Python two-stage router/merger (`BlueprintRouter` + `SectionMerger`) honoring slot `preferred_viz_types` scoped to primary `chart` slots (preventing `comparison_and_entities`'s `network_graph` from overriding `sankey` on `source`/`target`/`value` SQL rows) and routing extracted ontology graphs cleanly. `LAYER_0_CONSTITUTION` encourages grounded `create_view(kind="chart", rich_viz=...)` visuals even on web/document-only research runs.
- **Core reconciler & hydration (`omni_bi/reports/reconciler.py`, `api/routes/reports.py`):** `hydrate_blueprint_visuals()` normalizes same-unit KPI figures (`$B/$M/$K` → `USD $M`, `₹ crore/lakh` → `INR ₹ Cr`, excluding calendar years/ranges and mixed units), computes `bullet` reference markers from the group average, derives up to 3 compatible pinned chart types per slot, prunes unpinned auto-derived `rv_<slot_id>_*` specs on `PUT /v1/projects/{id}/report/blueprint`, materializes unlocked empty `comparison_and_entities` (`network_graph`) and `visual_analysis` (ontology entity-type counts) slots, and leaves untouched v1 blocks at `updated_in_version == 1` on follow-up turns.
- **Ontology-before-report ordering & resilient tool inputs:** Both `api/routes/internal_rpc.py` (`commit_run`) and `harness/engine.py` run ontology extraction *before* reconciling the living report so Turn 1 includes freshly extracted nodes and edges. `CreateViewInput` (`plugins/tools/create_view.py`) coerces JSON-stringified `params` dicts via a `mode="before"` field validator.
- **Gateway startup & timeout hardening:** `build_harness_llm()` returns `GatewayPlaceholderLLM` when `llm_gateway_mode == "core"` (no `LLM_API_KEY` required in `vernier-harness`; `loop.py` passes `active_llm` to subagents). `omni_bi/llm_gateway.py` wraps upstream calls in `asyncio.timeout()` and raises `LlmGatewayTimeoutError` (HTTP `504` in `internal_rpc.py`); `vernier_harness/tools.py` widens the RPC read buffer to `+30.0s`, and `CoreGatewayHarnessLLM.chat()` maps `httpx.TimeoutException`/`HTTPError` to `HarnessLLMError`.
- **Rich renderer & mobile stacking (`RichChartRenderer.tsx`, `richVizOptions.ts`, `ReportBlueprintDrawer.tsx`, `WorkspaceSplit.tsx`):** `richVizOptions.ts` anchors explicit and inferred ending `waterfall` total bars at `0` with a separate `Total` series. `ReportBlueprintDrawer.tsx` displays save confirmation/errors in the sticky bottom footer above **Save Outline**. On phones (`< 768px`), `MobileNav` sits at `z-40` while `mobile-rail-sheet` and `BottomSheet` sit at `z-50` (`SheetProvider` wraps `<App />` in `web/src/main.tsx` so modal sheets still layer above the thread sheet), using `h-[78dvh] max-h-[82dvh]` and `pb-[env(safe-area-inset-bottom)]`.

Reference tests: `tests/test_v2_1_phase3_blueprints_and_diffs.py`, `tests/test_living_report_e2e.py`, `web/src/components/views/RichChartRenderer.test.tsx`, `web/src/components/ReportBlueprintDrawer.test.tsx`, and `web/src/components/ReportDiffView.test.tsx`.

## 24. v2.1 Phase 4 Architecture — Fact-Check Export, Provenance & Phase 3 Fixes

- **Remote Harness provenance parity (`harness/provenance.py`, `api/routes/internal_rpc.py`):** In `HARNESS_MODE=remote` (Docker Compose, Helm, `kind`, Kubernetes), `commit_run()` now calls `harvest_provenance_from_tool_outputs()` over `body.sql_results` and `body.doc_snippets` (strictly filtered to `principal.project_id` and `verified_observed`), persisting full `sql_queries`, row coverage, filters, verbatim `passages`, and freshness timestamps into `runs.provenance_json` without adding any `omni_bi` import to `vernier-harness`.
- **Multi-dataset Silver snapshot & diff integrity (`plugins/tools/duckdb_sql.py`, `reports/reconciler.py`, `reports/diff_engine.py`, `store/{postgres,sqlite}_reports.py`):** `duckdb_sql` includes `snapshot_id` per referenced dataset in `data["datasets"]`; `views_to_rich_viz_specs()` resolves matching `(backing_sql, snapshot_id)` pairs via `_matching_sql_lineage()`. Consecutive locked-slot-only runs (`from_version == to_version`) merge pending `locked_suggestion` items via `merge_locked_suggestion_diffs()` instead of overwriting earlier suggestions on `UNIQUE (report_id, from_version, to_version)`. `update_diff_suggestion_status()` flips only `status == "pending"` rows.
- **Bounded dynamic blueprint evolution (`vernier_harness/report_reconciler.py`):** `_llm_route_slot()` now parses and validates optional `BlueprintEvolutionPatch` proposals (`add_slot` only when `len(slots) < max_slots`, and `consolidate_slots` excluding locked slots) while keeping existing-slot merging as the default and deterministic fallback.
- **Zero-browser hardened export stack (`reports/chart_svg.py`, `reports/exporters.py`, `reports/fact_check.py`, `reports/patcher.py`):** Uses **WeasyPrint 70 + CairoSVG + pure-Python SVG charts + `python-docx`** (~50–65 MB image delta, zero Chromium/Playwright, zero `/dev/shm`, zero `--no-sandbox`, zero Alembic migration — `expectedSchemaVersion` remains `"14"`). `chart_svg.py` renders all 27 `VizType` specs to XML-escaped inline SVG (plus bundled `src/omni_bi/reports/assets/worldMini.json` for geo maps) and 2× PNGs for DOCX. `render_html_to_pdf_bytes()` uses a `_DenyAllURLFetcher` subclassing `weasyprint.urls.URLFetcher` (`allowed_protocols=()`, `allow_redirects=False`, `fail_on_errors=False`, unconditionally raising in `fetch()`) to guarantee zero SSRF/LFI during PDF compilation. `Dockerfile` installs minimal Pango/Cairo/GDK-Pixbuf/Liberation/DejaVu libraries and sets `XDG_CACHE_HOME=/tmp/.cache`, `XDG_CONFIG_HOME=/tmp/.config` for `readOnlyRootFilesystem: true` pods; `compose.yaml` and Helm (`values.yaml`, `deployment-core.yaml`) expose `EXPORT_TIMEOUT_SECONDS`, `EXPORT_MAX_CONCURRENCY`, and `EXPORT_MAX_CHART_ROWS`.
- **REST & HITL action upgrades (`api/routes/reports.py`, `plugins/actions/export_report.py`, `security/audit.py`):** `GET /v1/projects/{id}/report/blocks/{block_id}/provenance` delegates to `build_block_provenance()` (adding `version_runs`, `passages`, dataset `sample_rows`/`columns`/`blob_hash`, document `ingested_at`/`published_at`/`content_hash`/page hints, and run SQL fallback). `POST /v1/projects/{id}/report/export` supports `pdf`, `docx`, `markdown`, and `html` with `include_fact_check_appendix: bool = True`, semaphore + `asyncio.wait_for` guards, `Cache-Control: no-store`, and `report.exported` audit logging. The HITL `export_report` decision action (`requires_approval = True`) also supports `md`, `html`, `pdf`, and `docx` with an optional Fact-Check Appendix.
- **UI (`VerifyClaimDrawer.tsx`, `ReportCanvas.tsx`, `WorkspaceSplit.tsx`, `api/client.ts`):** `ReportCanvas` always exposes **Verify** when `projectId` is provided (persists across reloads and historical versions), opening `VerifyClaimDrawer` with fallback to active-run `TrustDetails`. `WorkspaceSplit`'s Export menu adds **PDF / DOCX / Markdown / HTML**, an **Include Fact-Check Appendix** toggle initialized from `GET /v1/settings/me`, a default-format badge, busy indicator, binary `Blob` downloads, and inline error banners.

Reference tests: `tests/test_v2_1_phase4_export_and_provenance.py`, `web/src/components/VerifyClaimDrawer.test.tsx`, and `web/src/components/ReportCanvas.test.tsx`. `uv run vernier k8s smoke` (and `vernier compose smoke`) also verifies `cairosvg`, `python-docx`, and `weasyprint` rendering inside Core.

## 25. v2.1 Phase 5 Architecture — Playbook/Pack Builders, Starter Briefs, De-Jargon & Unified Ops CLI

| Module | Responsibility |
| :--- | :--- |
| `omni_bi/plugins/authoring.py` | Guided `SKILL.md` rendering, safe zip packaging, and dry-run syntax validation (`vernier-sandbox` or `ast.parse`). |
| `omni_bi/api/routes/onboarding.py` | `GET /v1/onboarding/starter-packs` (`viewer+`) and `POST /v1/onboarding/starter-packs/{pack_id}/launch` (`analyst+`). |
| `omni_bi/onboarding/__init__.py` | Public exports for Starter Pack models, loader, and provisioner. |
| `omni_bi/onboarding/models.py` | Pydantic models for Starter Pack manifests, summaries, and launch responses. |
| `omni_bi/onboarding/loader.py` | Safe path-validated loader for bundled manifests, blueprints, sample CSV/PDFs, and Playbooks. |
| `omni_bi/onboarding/provisioner.py` | Zero-LLM `< 3s` provisioner ingesting CSV + PDF, seeding Living Brief, Blueprint, Ontology, and 2 Playbooks. |
| `omni_bi/ops/__init__.py` | Exports unified `compose_app`, `k8s_app`, and `cloud_app` Typer groups. |
| `omni_bi/ops/runner.py` | `ShellRunner` (`list[str]` argv, zero `shell=True`, `--dry-run`, secret redaction, streaming pipes, destructive guards). |
| `omni_bi/ops/compose.py` | `vernier compose` commands (`up`, `stop`, `restart`, `down`, `status`, `logs`, `backup`, `clean`, `smoke`). |
| `omni_bi/ops/k8s.py` | `vernier k8s` commands (`up`, `resume`, `pause`, `stop-cluster`, `secrets sync`, `upgrade`, `rollback`, `status`, `queues`, `logs`, `uninstall`, `wipe`, `delete-cluster`, `smoke`). |
| `omni_bi/ops/cloud.py` | `vernier cloud` commands (`init`, `push`, `values`, `secrets`, `deploy`, `pause`, `resume`, `audit`, `uninstall`, `destroy`) for GCP GKE + EKS/AKS plans. |
| `omni_bi/ops/smoke.py` | Shared Python smoke suite covering isolation, egress, hot-reload, limits reload, model `403`, Phase 4 PDF/PNG, and Phase 5 starter packs/dry-run. |
| `web/src/components/PlaybookBuilderModal.tsx` | Guided Visual Playbook Builder with live `SKILL.md` preview, dry-run test, and external import tab. |
| `web/src/components/PackBuilderModal.tsx` | Visual Research Pack Builder with default `ReportBlueprint` slots editor. |
| `web/src/components/StarterPackGallery.tsx` | Hosted-first 60-second Starter Brief gallery + Self-Hosted first-run setup banner. |
| `web/src/components/PlaybookSlashPicker.tsx` | `/playbook` slash picker popover in Ask and follow-up composers. |

Reference tests: `tests/test_v2_1_phase5_builders_and_onboarding.py`, `tests/unit/test_ops_cli.py`, `web/src/components/PlaybookBuilderModal.test.tsx`, and `web/src/components/StarterPackGallery.test.tsx`.

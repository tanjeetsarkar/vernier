# Vernier v1.0 — Phased Implementation Roadmap & Verification Gates

**Status:** Execution Plan  
**Goal:** Bring `tanjeetsarkar/vernier` from v0.3 to a stable, resilient, self-hosted production v1.0 without architectural drift.  
**Rule for Builders:** Complete milestones strictly in order (**M1 -> M2 -> M3 -> M4 -> M5**). Do not start the next milestone until every verification command in the current milestone exits with code `0`.

---

## Milestone Overview

| Milestone | Theme | Core Deliverables | Exit Gate |
| :--- | :--- | :--- | :--- |
| **M1** | Self-Hosted Packaging & Worker Isolation | Root `Dockerfile`, `compose.yaml`, Alembic migrations, `omni-bi worker`, `/healthz` + `/readyz` | `docker compose up` serves API + Worker cleanly |
| **M2** | Resilient Medallion Pipeline (`dlt` + Parquet + DLQ) | `dlt_connector`, Pandera `quality.py`, `dlq.py`, Read-Only DuckDB over Silver Parquet, `/v1/pipelines/*` | Concurrent ingest + SQL query passes with zero lock errors |
| **M3** | Search-First & Mandatory Auto-Visualize Harness | `web_organizer.py`, `auto_visualizer.py`, updated `harness/engine.py` state machine | 100% of test runs emit >= 1 `ViewSpec`; missing-data queries auto-search & structure |
| **M4** | Behavior-Driven UI Refactor & Vernier Branding | 3-destination nav (`Workspace`, `Data`, `Actions`), `AskSurface`, `WorkspaceSplit`, Tailwind v4 tokens, `VernierLogo`, ECharts theme | Playwright E2E suite passes desktop + mobile |
| **M5** | Production Actions, Watches & Hardening | `trigger_workflow` (n8n/Windmill), `notify` (Apprise), `watches.py`, OIDC/Local auth + RBAC, Fernet secrets, `omni-bi backup/restore`, Docling optional profile | Full security, backup/restore & HITL E2E tests pass |

---

## M1: Self-Hosted Packaging & Worker Isolation

### Tasks
- **M1.1 — Health Probes & Graceful Shutdown:** Add `src/omni_bi/api/routes/health.py` (`/healthz`, `/readyz`) and register in `src/omni_bi/api/app.py`. Record worker heartbeat timestamp in `MetadataStore`.
- **M1.2 — Alembic Migrations:** Initialize `alembic.ini` and `alembic/` capturing existing v0.3 SQLite tables as baseline revision `0001_v0_3_baseline`, then add `0002_v1_0_pipeline_and_watches` for `sync_schedules`, `pipeline_runs`, `dlq_records`, and `watches`.
- **M1.3 — Durable Worker Loop:** Create `src/omni_bi/worker/queue.py`, `runner.py`, and `tasks.py`. Add `omni-bi worker` CLI subcommand in `src/omni_bi/cli.py`. Support idempotency keys, exponential backoff (3 retries), and `SIGTERM` graceful drain.
- **M1.4 — Containerization:** Add root `Dockerfile` (multi-stage Node + Python 3.12 `uv`) and `compose.yaml` with profiles (`search`, `docs`, `actions`, `team`).

### Verification Gate M1
```bash
uv run ruff check src/ tests/
uv run pyright src/
uv run pytest tests/test_health.py tests/test_worker_queue.py
docker compose config --quiet
```

---

## M2: Resilient Medallion Pipeline (`dlt` + Parquet + DLQ)

### Tasks
- **M2.1 — Pipeline Models & Store:** Create `src/omni_bi/pipeline/models.py` and `src/omni_bi/pipeline/dlq.py`. Extend `MetadataStore` in `src/omni_bi/store/base.py` and implement SQLite methods for `PipelineRun`, `SyncSchedule`, and `DlqRecord`.
- **M2.2 — Pandera Quality Gate:** Create `src/omni_bi/pipeline/quality.py` validating non-empty tables, `snake_case` columns, null-rate spikes, and schema drift against `semantic_entries`. Quarantine malformed rows to `dlq_records`.
- **M2.3 — Medallion Writer & Read-Only DuckDB:** Create `src/omni_bi/pipeline/medallion.py` (Bronze SHA-256 blob -> Silver immutable Parquet snapshot). Update `src/omni_bi/store/duckdb_store.py` so `vernier-api` reads Parquet snapshots via in-memory read-only DuckDB with `memory_limit='1GB'`.
- **M2.4 — `dlt` Connector & Pipeline Routes:** Add `src/omni_bi/plugins/ingestors/dlt_connector.py` and `src/omni_bi/api/routes/pipelines.py` (`POST /v1/pipelines/{source_id}/sync`, `GET /v1/pipelines/runs`, `POST /v1/pipelines/dlq/{dlq_id}/replay`). Update `rss_news.py` and `web_url.py` to persist ETag/Last-Modified state and run via `vernier-worker`.

### Verification Gate M2
```bash
uv run pytest tests/test_medallion_pipeline.py tests/test_dlt_connector.py tests/test_duckdb_concurrency.py
uv run ruff check src/ tests/
```

---

## M3: Search-First & Mandatory Auto-Visualize Harness

### Tasks
- **M3.1 — Mandatory Fallback Visualizer:** Create `src/omni_bi/harness/auto_visualizer.py` implementing `ensure_mandatory_view()` (`kpi_strip`, `chart`, `table`, or `brief`).
- **M3.2 — Web Organizer:** Create `src/omni_bi/harness/web_organizer.py` that executes `web_search` + `net/` fetch when `data_coverage` is `MISSING` or `PARTIAL`, saves Bronze blobs, indexes Silver documents, and extracts quantitative comparisons into a scoped Parquet table `web_extracted_<run_id>`.
- **M3.3 — Harness State Machine Integration:** Update `src/omni_bi/harness/engine.py` to enforce the 5-stage pipeline (`Probe -> Auto-Acquire/Organize -> Analyze -> Mandatory View Gate -> Action/Complete`) and emit `data_organized` and `view_created` SSE events.

### Verification Gate M3
```bash
uv run pytest tests/test_auto_visualizer.py tests/test_web_organizer.py tests/test_harness_mandatory_view.py
```

---

## M4: Behavior-Driven UI Refactor & Vernier Branding

### Tasks
- **M4.1 — Vernier Design Tokens & Brand Mark:** Replace `web/src/index.css` with the Vernier Tailwind v4 `@theme` palette (light + dark), add `web/src/components/VernierLogo.tsx`, and add `web/src/lib/chartTheme.ts` applied to ECharts views.
- **M4.2 — 3-Destination Navigation:** Refactor `WorkspaceBar.tsx`, `MobileNav.tsx`, and `App.tsx` to expose strictly 3 routes: `Workspace`, `Data`, `Actions`.
- **M4.3 — `AskSurface` & `WorkspaceSplit`:** Build `web/src/components/AskSurface.tsx` (single omnibox with drag-and-drop) and `web/src/components/WorkspaceSplit.tsx` (left collapsible `AnalysisRail` + right primary `InsightStage` with `Insights | Evidence Graph | Data` toggle and inline `TrustDrawer` trigger).
- **M4.4 — `DataHub` & `ActionHub`:** Consolidate `SourcesPanel`, `FreshnessStrip`, DLQ alerts, and `SemanticPanel` into `DataHub.tsx`; consolidate `DecisionsLog`, `DecisionCheckIn`, and `ApprovalCard` into `ActionHub.tsx`.

### Verification Gate M4
```bash
cd web && npm run typecheck && npm run lint && npm run test
cd web && npm run build
cd web && npm run e2e && npm run e2e:mobile
```

---

## M5: Production Actions, Watches & Self-Hosted Hardening

### Tasks
- **M5.1 — Action Plugins (n8n/Windmill + Apprise):** Implement `src/omni_bi/plugins/actions/trigger_workflow.py` (HMAC-SHA256 signed webhook) and `notify.py` (Apprise), both requiring SHA-256 bound `ApprovalRequest`.
- **M5.2 — Docling Optional Parser & Recurring Watches:** Implement `src/omni_bi/plugins/ingestors/docling_parser.py` (falls back to `pypdf` if `DOCLING_URL` unset) and `src/omni_bi/api/routes/watches.py` (re-run endorsed queries on data refresh + update `DecisionCheckIn`).
- **M5.3 — Auth, RBAC, Secrets & Backup CLI:** Add `src/omni_bi/security/auth.py` (`local`, `forward_auth`, `oidc`), `rbac.py`, `secrets.py` (Fernet), and `omni-bi backup` / `restore` commands in `src/omni_bi/cli.py`.

### Verification Gate M5
```bash
uv run pytest tests/test_actions_hitl.py tests/test_security_rbac.py tests/test_backup_restore.py
uv run ruff check src/ tests/ && uv run pyright src/
docker compose --profile search --profile actions config --quiet
```

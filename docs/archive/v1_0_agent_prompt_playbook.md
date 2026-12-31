# Vernier v1.0 — Low-Reasoning Model (Helium / Hydrogen) Agent Prompt Playbook

**Purpose:** This playbook breaks Vernier v1.0 into small, bounded, drift-proof coding prompts designed for fast, lower-reasoning models (such as Helium / Hydrogen).  
**How to Use:** Run **one prompt per session/turn**. Always paste the **Global System Preamble** first, attach or reference only the files listed under `READ FIRST`, and run the `VERIFY` command before moving to the next prompt.

---

## Global System Preamble (Include in Every Prompt)

```text
You are implementing a single bounded task for the Vernier (Omni-BI v1.0) codebase.
STRICT RULES — DO NOT VIOLATE:
1. Only create or modify the exact files listed in "FILES TO TOUCH". Never refactor unrelated files.
2. Follow the exact Pydantic models, routes, Tailwind tokens, and TypeScript props defined in:
   - docs/v1_0_spec_architecture_and_pipeline.md
   - docs/v1_0_spec_ux_ia_and_branding.md
3. Do NOT introduce new libraries unless explicitly named in the task prompt.
4. Keep DuckDB strictly read_only in FastAPI routes; all Parquet writes happen in worker/pipeline code.
5. Every completed research run must guarantee >= 1 ViewSpec via auto_visualizer.py.
6. Never add extra top-level navigation tabs beyond Workspace, Data, and Actions.
7. Write focused unit tests for every new module before finishing.
```

---

## Milestone 1 Prompts — Packaging & Worker

### Prompt M1.1 — Health Endpoints
- **READ FIRST:** `src/omni_bi/api/app.py`, `src/omni_bi/store/base.py`, `docs/v1_0_spec_architecture_and_pipeline.md` (Section 6.3)
- **FILES TO TOUCH:** `src/omni_bi/api/routes/health.py` (new), `src/omni_bi/api/app.py` (edit), `tests/test_health.py` (new)
- **TASK:** Implement `GET /healthz` returning `200 {"status": "ok"}` and `GET /readyz` verifying `MetadataStore` connectivity and returning `200 {"status": "ready", "db": "ok"}` or `503` on failure. Register the router in `app.py` without auth requirements. Write unit tests in `tests/test_health.py`.
- **VERIFY:** `uv run pytest tests/test_health.py && uv run ruff check src/omni_bi/api/routes/health.py`

### Prompt M1.2 — Worker Queue & CLI
- **READ FIRST:** `src/omni_bi/cli.py`, `src/omni_bi/store/sqlite_base.py`, `docs/v1_0_spec_architecture_and_pipeline.md` (Sections 2 & 6.3)
- **FILES TO TOUCH:** `src/omni_bi/worker/__init__.py`, `src/omni_bi/worker/queue.py`, `src/omni_bi/worker/runner.py`, `src/omni_bi/worker/tasks.py`, `src/omni_bi/cli.py`, `tests/test_worker_queue.py`
- **TASK:** Implement a SQLite-backed durable job queue (`JobQueue` with `enqueue`, `claim_next`, `complete`, `fail_with_retry`) using `idempotency_key` deduplication and max 3 retries with exponential backoff (`2^attempt` seconds). Add `omni-bi worker` command in `cli.py` that polls `JobQueue` and handles `SIGINT`/`SIGTERM` cleanly. Write tests verifying deduplication and retry logic.
- **VERIFY:** `uv run pytest tests/test_worker_queue.py && uv run pyright src/omni_bi/worker/`

### Prompt M1.3 — Dockerfile & Compose Profiles
- **READ FIRST:** `pyproject.toml`, `web/package.json`, `web_search/compose.yaml`, `docs/v1_0_spec_architecture_and_pipeline.md` (Sections 6.1–6.2)
- **FILES TO TOUCH:** `Dockerfile` (new), `compose.yaml` (new), `.dockerignore` (new)
- **TASK:** Create the multi-stage `Dockerfile` and profile-based `compose.yaml` (`default`, `search`, `docs`, `actions`, `team`) verbatim from Section 6.1 and 6.2 of the architecture spec. Add `.dockerignore` excluding `.git`, `.venv`, `web/node_modules`, and `data/`.
- **VERIFY:** `docker compose config --quiet`

---

## Milestone 2 Prompts — Resilient Medallion Pipeline

### Prompt M2.1 — Pipeline Models & Quality Gate
- **READ FIRST:** `docs/v1_0_spec_architecture_and_pipeline.md` (Sections 3.2 & 3.4)
- **FILES TO TOUCH:** `src/omni_bi/pipeline/__init__.py`, `src/omni_bi/pipeline/models.py`, `src/omni_bi/pipeline/quality.py`, `src/omni_bi/pipeline/dlq.py`, `tests/test_medallion_pipeline.py`
- **TASK:** Implement exact Pydantic models (`PipelineStage`, `SyncSchedule`, `QualityCheckResult`, `PipelineRun`, `DlqRecord`) in `models.py`. Implement `validate_dataframe()` in `quality.py` that normalizes columns to `snake_case`, checks non-empty rows, flags null-rate spikes > 50% as warnings, and separates malformed rows into `DlqRecord` objects. Write unit tests covering valid, degraded (partial DLQ), and empty datasets.
- **VERIFY:** `uv run pytest tests/test_medallion_pipeline.py`

### Prompt M2.2 — Medallion Writer & Read-Only DuckDB
- **READ FIRST:** `src/omni_bi/store/duckdb_store.py`, `src/omni_bi/store/blob_store.py`, `docs/v1_0_spec_architecture_and_pipeline.md` (Section 3.5)
- **FILES TO TOUCH:** `src/omni_bi/pipeline/medallion.py`, `src/omni_bi/store/duckdb_store.py`, `tests/test_duckdb_concurrency.py`
- **TASK:** Implement `promote_to_silver()` in `medallion.py` that stores raw input in `BlobStore` (Bronze), validates via `quality.py`, and writes an immutable Parquet file to `data/silver/<dataset_id>/<snapshot_id>.parquet`. Update `DuckDBStore` to execute queries against an in-memory DuckDB connection (`memory_limit='1GB'`, `threads=2`) registering Silver Parquet views, preventing writer locks. Write a concurrency test running a Parquet write while executing 10 parallel SQL queries.
- **VERIFY:** `uv run pytest tests/test_duckdb_concurrency.py`

### Prompt M2.3 — `dlt` Connector & Pipeline API Routes
- **READ FIRST:** `src/omni_bi/plugins/protocols.py`, `src/omni_bi/api/routes/ingest.py`, `docs/v1_0_spec_architecture_and_pipeline.md` (Section 3.3)
- **FILES TO TOUCH:** `pyproject.toml` (add `dlt[parquet]`), `src/omni_bi/plugins/ingestors/dlt_connector.py`, `src/omni_bi/api/routes/pipelines.py`, `src/omni_bi/api/app.py`, `tests/test_dlt_connector.py`
- **TASK:** Implement `DltConnectorIngestor` following Section 3.3 and expose `POST /v1/pipelines/{source_id}/sync` (enqueues worker job, returns `202`), `GET /v1/pipelines/runs`, and `POST /v1/pipelines/dlq/{dlq_id}/replay`. Mock the remote HTTP source in `tests/test_dlt_connector.py`.
- **VERIFY:** `uv run pytest tests/test_dlt_connector.py`

---

## Milestone 3 Prompts — Search-First & Mandatory Auto-Visualize

### Prompt M3.1 — Mandatory Fallback Visualizer
- **READ FIRST:** `src/omni_bi/view_models.py`, `src/omni_bi/plugins/visualizers/`, `docs/v1_0_spec_architecture_and_pipeline.md` (Section 4.2)
- **FILES TO TOUCH:** `src/omni_bi/harness/auto_visualizer.py`, `tests/test_auto_visualizer.py`
- **TASK:** Implement `ensure_mandatory_view()` with deterministic selection: 1 row with 1–4 cols -> `kpi_strip`; >=2 rows with numeric col -> `chart`; other tabular rows -> `table`; text/docs only -> `brief`. Write tests covering all 4 branches plus passthrough when `existing_views` is non-empty.
- **VERIFY:** `uv run pytest tests/test_auto_visualizer.py`

### Prompt M3.2 — Auto Web Organizer & Harness Integration
- **READ FIRST:** `src/omni_bi/harness/engine.py`, `src/omni_bi/harness/routing.py`, `src/omni_bi/net/search.py`, `docs/v1_0_spec_architecture_and_pipeline.md` (Section 4.1)
- **FILES TO TOUCH:** `src/omni_bi/harness/web_organizer.py`, `src/omni_bi/harness/engine.py`, `tests/test_harness_mandatory_view.py`
- **TASK:** Implement `WebOrganizer` to run web search + fetch when `data_coverage` is `MISSING` or `PARTIAL`, store Bronze blobs, index Silver documents, and emit SSE event `data_organized`. Wire `WebOrganizer` and `ensure_mandatory_view()` into `HarnessEngine.run()` so every completed run emits `view_created` before `run_completed`. Write tests using mock LLM + mock search verifying zero text-only runs.
- **VERIFY:** `uv run pytest tests/test_harness_mandatory_view.py`

---

## Milestone 4 Prompts — Behavior-Driven UI & Branding

### Prompt M4.1 — Vernier Branding & ECharts Theme
- **READ FIRST:** `web/src/index.css`, `docs/v1_0_spec_ux_ia_and_branding.md` (Sections 3.2–3.4)
- **FILES TO TOUCH:** `web/src/index.css`, `web/src/components/VernierLogo.tsx` (new), `web/src/lib/chartTheme.ts` (new), `web/src/components/views/ChartView.tsx` (apply theme)
- **TASK:** Apply the exact Tailwind v4 `@theme` light/dark variables in `index.css`, create `VernierLogo.tsx`, and wire `VERNIER_ECHARTS_BASE` into the ECharts renderer. Do not change any layout logic in this prompt.
- **VERIFY:** `cd web && npm run typecheck && npm run lint && npm run build`

### Prompt M4.2 — 3-Destination Navigation & `AskSurface`
- **READ FIRST:** `web/src/App.tsx`, `web/src/components/WorkspaceBar.tsx`, `web/src/components/MobileNav.tsx`, `docs/v1_0_spec_ux_ia_and_branding.md` (Sections 2 & 4)
- **FILES TO TOUCH:** `web/src/App.tsx`, `web/src/components/WorkspaceBar.tsx`, `web/src/components/MobileNav.tsx`, `web/src/components/AskSurface.tsx` (new)
- **TASK:** Replace the 5 top-level tabs with strictly 3 destinations (`Workspace`, `Data`, `Actions`) using `VernierLogo`. Implement `AskSurface.tsx` with a single centered omnibox supporting text query, URL/RSS paste, and file drag-and-drop with inline ingestion progress pill. Keep at most 3 starter chips below.
- **VERIFY:** `cd web && npm run typecheck && npm run test`

### Prompt M4.3 — `WorkspaceSplit`, `DataHub` & `ActionHub`
- **READ FIRST:** `web/src/components/ThreadChat.tsx`, `web/src/components/ViewCanvas.tsx`, `web/src/components/SourcesPanel.tsx`, `web/src/components/DecisionsLog.tsx`, `docs/v1_0_spec_ux_ia_and_branding.md` (Section 1 & 2.1)
- **FILES TO TOUCH:** `web/src/components/WorkspaceSplit.tsx` (new), `web/src/components/DataHub.tsx` (new), `web/src/components/ActionHub.tsx` (new), `web/src/App.tsx`
- **TASK:** Build `WorkspaceSplit.tsx` combining collapsible left `AnalysisRail` (380px) with right primary `InsightStage` (`Insights | Evidence Graph | Data` segmented toggle + inline `TrustDrawer` button). Assemble `DataHub.tsx` (sources + freshness + DLQ + metrics) and `ActionHub.tsx` (approvals + decisions + watches). Wire all 3 into `App.tsx`.
- **VERIFY:** `cd web && npm run typecheck && npm run lint && npm run build && npm run test`

---

## Milestone 5 Prompts — Actions, Security & Ops

### Prompt M5.1 — n8n/Windmill & Apprise Action Plugins
- **READ FIRST:** `src/omni_bi/plugins/actions/webhook.py`, `docs/v1_0_spec_architecture_and_pipeline.md` (Section 5)
- **FILES TO TOUCH:** `pyproject.toml` (add `apprise`), `src/omni_bi/plugins/actions/trigger_workflow.py`, `src/omni_bi/plugins/actions/notify.py`, `tests/test_actions_hitl.py`
- **TASK:** Implement `TriggerWorkflowAction` (HMAC-SHA256 `X-Vernier-Signature`) and `NotifyAction` (Apprise), both setting `requires_approval = True`. Test approval pause and execution after approval.
- **VERIFY:** `uv run pytest tests/test_actions_hitl.py`

### Prompt M5.2 — Auth, RBAC, Secrets & Backup CLI
- **READ FIRST:** `src/omni_bi/api/deps.py`, `src/omni_bi/redact.py`, `src/omni_bi/cli.py`, `docs/v1_0_spec_architecture_and_pipeline.md` (Sections 6.3 & 7)
- **FILES TO TOUCH:** `src/omni_bi/security/__init__.py`, `src/omni_bi/security/auth.py`, `src/omni_bi/security/rbac.py`, `src/omni_bi/security/secrets.py`, `src/omni_bi/cli.py`, `tests/test_security_rbac.py`, `tests/test_backup_restore.py`
- **TASK:** Implement `OMNI_BI_AUTH_MODE` (`local`, `forward_auth`, `oidc` stub), project RBAC dependency (`require_role("approver")` on approval routes), Fernet secret encryption helper, and `omni-bi backup` / `omni-bi restore` CLI commands. Verify role enforcement and round-trip backup integrity in tests.
- **VERIFY:** `uv run pytest tests/test_security_rbac.py tests/test_backup_restore.py`

---

## Drift Self-Check Checklist (Run After Every Milestone)

- [ ] Did I touch any file outside `FILES TO TOUCH`? If yes, revert it.
- [ ] Does `vernier-api` ever open DuckDB in write mode? Must be **No**.
- [ ] Can a research run finish without emitting a `ViewSpec`? Must be **No**.
- [ ] Are there more than 3 top-level navigation tabs in `WorkspaceBar.tsx`? Must be **No**.
- [ ] Do all automated checks (`ruff`, `pyright`, `pytest`, `npm run typecheck`, `npm run build`) pass with zero errors? Must be **Yes**.

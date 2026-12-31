# V0_2_IMPLEMENTATION_ROADMAP.md — Vernier (`omni-bi`) v0.2 Milestone Plan (M6–M10)

This roadmap picks up directly after Vernier's completed **M0–M5** (`v0.1.0`). Execute milestones **strictly in order**. Because Vernier enforces documentation sync via `tests/unit/test_docs.py` and `.githooks/commit-msg`, every milestone includes a mandatory doc-sync check before moving on.

## Status (as built)

| Milestone | Status | Verified by |
| :--- | :--- | :--- |
| M6 Semantic layer & stability-ordered prompts | Done | `tests/unit/test_semantic_store.py`, `tests/unit/test_prompts.py`, `tests/integration/test_semantic_api.py`, `web/e2e/workbench.spec.ts` |
| M7 Instant auto-digest & starter chips | Done | `tests/unit/test_auto_digest.py`, `tests/integration/test_ingest_digest.py`, `web/e2e/workbench.spec.ts` |
| M8 Trust drawer, provenance & citation popovers | Done | `tests/unit/test_provenance.py`, `tests/unit/test_sqlite_migration.py`, `tests/integration/test_runs_api.py`, `web/src/components/CitedMarkdown.test.tsx`, `web/src/components/BottomSheet.test.tsx`, `web/e2e/workbench.spec.ts` |
| M9 Mobile-first ViewSpecs & responsive views | Done | `tests/unit/test_visualizers_v02.py`, `web/src/components/views/views.test.tsx`, `web/e2e/mobile.spec.ts` (`npm run e2e:mobile`), `web/e2e/workbench.spec.ts` |
| M10 End-to-end v0.2 verification & docs sync | Done | `tests/integration/test_v02_scenario.py` (fixture `tests/fixtures/mock_script_v02_mobile.json`), `web/e2e/mobile.spec.ts`, `web/e2e/guide.shots.ts` (`npm run screenshots`, `guide-v02` project), `tests/unit/test_docs.py` |

As-built contract changes are recorded in [core_schemas_and_plugins_spec.md §7](../architecture/core_schemas_and_plugins_spec.md#7-v02-additions-m6m10).

## Global Verification Gate (Run After Every Milestone)

```bash
# Backend
uv run ruff check .
uv run pyright
uv run pytest

# Frontend (when web/ changes)
cd web && npm run lint && npm run test && npm run build
```

---

## Milestone 6: Lightweight Semantic Layer & Stability-Ordered Prompts

**Goal:** Add persistent metrics, glossary definitions, and 1-click `endorsed=true` query compounding to dramatically improve DuckDB SQL accuracy and prompt-cache hit rates.

### Backend Changes
- **`src/omni_bi/models.py`**: Add `SemanticEntry` model.
- **`src/omni_bi/store/sqlite_knowledge.py` & `base.py`**: Add `semantic_entries` table (idempotent `CREATE TABLE IF NOT EXISTS`), CRUD methods, and deterministic sorted retrieval (`list_semantic_entries(endorsed_only=True)`).
- **`src/omni_bi/harness/prompts.py`**: Reorder system prompt assembly into strict stability order: Static System Rules → Endorsed Semantic Block (capped at 4 KB, sorted by `name`) → Sorted Dataset Profiles → Thread History → Current Prompt.
- **`src/omni_bi/plugins/tools/lookup_semantic.py`**: New `Tool` plugin to search definitions/synonyms when the glossary exceeds 4 KB.
- **`src/omni_bi/api/routes/semantic.py` & `app.py`**: Register `/v1/semantic` CRUD routes and `POST /v1/runs/{run_id}/endorse`.
- **`src/omni_bi/cli.py`**: Add `omni-bi semantic import <path>` and `omni-bi semantic export <path>`.

### Frontend Changes
- **`web/src/api/types.ts` & `client.ts`**: Add semantic types and API calls.
- **`web/src/components/SourcesPanel.tsx`**: Add a compact **Glossary & Metrics** sub-tab to create/edit/toggle `endorsed` entries.
- **`web/src/components/RunCard.tsx`**: Add a **"Endorse Query"** button on completed runs that executed DuckDB SQL.

### Acceptance Criteria & Tests
- `tests/unit/test_semantic_store.py`: CRUD, duplicate name handling, YAML import/export round-trip.
- `tests/unit/test_prompts.py`: Verifies byte-identical prefix stability across consecutive turns when semantic entries and schemas haven't changed.
- `tests/integration/test_semantic_api.py`: Endorsing a completed run creates an `endorsed_query` entry and injects it into subsequent runs.
- `tests/unit/test_docs.py` passes after updating `docs/core_schemas_and_plugins_spec.md`, `docs/user_guide.md`, and `docs/developer_guide.md`.

---

## Milestone 7: Instant Day-1 Auto-Digest & Starter Chips

**Goal:** Eliminate blank-box paralysis by auto-generating an instant digest, headline KPI card, and 4–5 data-specific starter chips on every ingest.

### Backend Changes
- **`src/omni_bi/models.py`**: Add `StarterQuestion` and `SourceDigest`.
- **`src/omni_bi/config.py`**: Add `OMNI_AUTO_DIGEST_LLM: bool = False` (default deterministic for instant zero-latency local startup; opt-in LLM enrichment with 8 s timeout).
- **`src/omni_bi/store/sqlite_knowledge.py`**: Add `source_digests` table and `upsert_digest` / `get_digest` / `list_recent_digests`.
- **`src/omni_bi/services.py`**: Implement deterministic dataset digest builder (row count, date span, top numeric summaries, null warnings, `kpi_strip` headline view, 4 column-aware starter questions) and document digest builder (title, key sentences, hybrid cross-source question if datasets exist). Call automatically at the end of ingestion.
- **`src/omni_bi/api/routes/ingest.py` & `workspace.py`**: Return `digests` in `POST /v1/ingest`, add `GET /v1/sources/{source_id}/digest` and `GET /v1/workspace/starter-state`.

### Frontend Changes
- **`web/src/components/EmptyThreadHome.tsx` (New)**: Displays latest `SourceDigest` summary, inline headline KPI card, and clickable `StarterQuestion` chips that immediately launch a run.
- **`web/src/components/ThreadChat.tsx`**: Render `EmptyThreadHome` whenever the active thread has no runs.

### Acceptance Criteria & Tests
- `tests/unit/test_auto_digest.py`: Dropping `tests/fixtures/sample_sales.csv` produces a deterministic `SourceDigest` in `< 500 ms` with real column names in starter chips and zero LLM calls required.
- `tests/integration/test_ingest_digest.py`: `POST /v1/ingest` returns `digests`, and `GET /v1/workspace/starter-state` surfaces hybrid starter chips when both `sample_sales.csv` and `sample_news.xml` exist.
- `tests/unit/test_docs.py` passes with updated docs.

---

## Milestone 8: Progressive Trust Drawer, Provenance & Citation Popovers

**Goal:** Close the AI trust gap with automatic SQL/passage provenance capture, data freshness strips, and explicit uncertainty indicators.

### Backend Changes
- **`src/omni_bi/models.py`**: Add `CitedPassage` and `ExecutionProvenance`; add optional `provenance: ExecutionProvenance | None = None` to `ViewSpec` and `Run`.
- **`src/omni_bi/store/sqlite_base.py` & `sqlite_runs.py`**: Add idempotent migration adding `provenance_json TEXT NOT NULL DEFAULT '{}'` to `view_specs` and `runs` (preserving existing v0.1 databases cleanly).
- **`src/omni_bi/harness/dispatch.py` & `engine.py`**: Automatically harvest executed DuckDB SQL, row counts, sampling flags, and verbatim `doc_search`/`web_fetch` spans during a run; attach `ExecutionProvenance` to emitted `ViewSpec`s and `run_completed` events. Set `uncertainty_flags` automatically when `web_fetch` is blocked/empty or `doc_search` returns zero hits.

### Frontend Changes
- **`web/src/components/BottomSheet.tsx` (New)**: Single non-stacking mobile bottom sheet / desktop side drawer supporting browser Back (`popstate`) and explicit `X` close button.
- **`web/src/components/FreshnessStrip.tsx` (New)**: Compact source/row/timestamp + uncertainty flag bar mounted on `ViewCanvas` cards and `RunCard`.
- **`web/src/components/TrustDrawer.tsx` (New)**: *"How was this calculated?"* collapsible drawer / mobile `BottomSheet` showing exact SQL, row coverage, and verbatim source passages.
- **`web/src/components/CitedMarkdown.tsx` (Upgrade)**: Add top source-badge strip and turn inline `[N]` pills into clickable triggers opening the exact `CitedPassage` in a popover (desktop) or `BottomSheet` (mobile).

### Acceptance Criteria & Tests
- `tests/unit/test_provenance.py`: Verifies `ExecutionProvenance` captures exact SQL and verbatim passages without LLM self-reporting, and flags `"source_blocked"` when web fetch fails.
- `tests/unit/test_sqlite_migration.py`: Opening an existing v0.1 `omni.db` without `provenance_json` upgrades cleanly in-place with zero data loss.
- Frontend unit tests (`vitest`) verify `BottomSheet` never stacks two sheets and `CitedMarkdown` maps `[N]` pills strictly to retrieved passages.
- `tests/unit/test_docs.py` passes.

---

## Milestone 9: Mobile-First `ViewSpec`s & Responsive Stack Upgrades

**Goal:** Make every visualization crisp, readable, and touch-friendly on 360px–430px mobile viewports as well as desktop.

### Backend Changes
- **`src/omni_bi/models.py`**: Extend `ViewKind` and add `KpiStripSpec`, `CardListSpec`, `EgoExplorerSpec`, `AnomalyCardSpec`, and `ComparisonMatrixSpec`.
- **`src/omni_bi/plugins/visualizers/`**: Create `kpi_strip_spec.py`, `card_list_spec.py`, `ego_explorer_spec.py`, `anomaly_card_spec.py`, `comparison_matrix_spec.py`.
- **`src/omni_bi/plugins/tools/create_view.py`**: Accept all 9 `ViewKind` values and validate via the corresponding visualizer plugin.

### Frontend Changes
- **`web/src/components/views/`**:
  - Create `KpiStripView.tsx`, `CardListView.tsx`, `EgoExplorerView.tsx`, `AnomalyCardView.tsx`, `ComparisonMatrixView.tsx`.
  - Upgrade `ChartView.tsx`: `ResizeObserver`, explicit heights (`180px`/`300px`), `tooltip.confine = true`, fixed top readout bar for mobile finger-drag scrubbing (bypassing `echarts#16454`), scrollable legend chips when `> 6` series.
  - Upgrade `TableView.tsx`: `@container` / `< 640px` card-list default + toggle to sticky-first-column scrollable table (`columnPinning` + `position: sticky` + scroll shadow).
  - Upgrade `GraphView.tsx`: auto-switch to `EgoExplorerView` below `768px` with *"Open full canvas"* escape hatch.
- **`web/src/components/ViewCanvas.tsx`**: Dispatch all 9 `ViewKind`s inside `@container` wrappers.
- **`web/src/App.tsx`**: Add 4-tab mobile bottom navigation (`Sources`, `Research`, `Canvas`, `Decisions`) below `768px`.

### Acceptance Criteria & Tests
- `tests/unit/test_visualizers_v02.py`: Validates schema enforcement (e.g., `kpi_strip` rejects `> 6` items, `comparison_matrix` validates symmetric row lengths).
- `web/e2e/mobile.spec.ts` (Playwright at `390x844` iPhone viewport AND `1280x800` desktop):
  - Zero horizontal page overflow (`document.documentElement.scrollWidth <= window.innerWidth`).
  - `TableView` renders cards on mobile and toggles cleanly to sticky-column table.
  - `GraphView` renders `EgoExplorerView` on mobile and re-centers when tapping a neighbor.
  - `ChartView` updates top readout bar on tap/scrub without clipping.
  - Tapping a `[1]` citation opens `BottomSheet`, and pressing `X` or Back closes it cleanly.

---

## Milestone 10: End-to-End v0.2 Hybrid Mobile Verification & Docs Sync

**Goal:** Prove the complete v0.2 experience end-to-end, refresh documentation screenshots, and verify zero regressions against v0.1.

### Deliverables
- Update `tests/fixtures/mock_script_northeast.json` (or add `tests/fixtures/mock_script_v02_mobile.json`) exercising: CSV + RSS ingest → Auto-Digest → starter chip click → DuckDB SQL using an endorsed semantic metric → `kpi_strip` + `chart` + `anomaly_card` → `TrustDrawer` inspection → `Decision` with HITL approval.
- Update `web/e2e/guide.shots.ts` to capture mobile (`390x844`) and desktop screenshots for `docs/images/` (auto-digest home, KPI strip, Trust Drawer, Ego Explorer).
- Update `docs/user_guide.md`, `docs/developer_guide.md`, `docs/architecture.md`, `docs/core_schemas_and_plugins_spec.md`, and `docs/implementation_roadmap.md` so `tests/unit/test_docs.py` passes cleanly.

---

## Revisit Triggers for v0.3 (Do NOT Build in v0.2)

Only graduate to v0.3 scaling features when real usage crosses these thresholds:

| v0.3 Candidate Feature | Concrete Trigger to Build |
| :--- | :--- |
| **Scheduled Watchlists & Push Briefings** | Users repeat the same playbook manually `>= 3` times/week and want delta-only email/webhook digests. |
| **One-Tap Standalone HTML/DuckDB-WASM Decision Card Export** | Users regularly need to share interactive filtered charts with non-Vernier recipients who have no server access. |
| **DuckDB 2.0 Quack Server Mode + `diskcache` Widget Endpoints** | Running `> 1` FastAPI worker, `> 100 MB` active datasets, or `> 1 s` chart reload latency. |
| **Multi-Tier LLM Routing (Fast vs. Frontier)** | Cloud LLM spend becomes noticeable during routine ingestion/triage vs. deep synthesis. |

# V0_2_AGENT_PROMPT_PLAYBOOK.md — Ready-to-Use Coding Agent Prompts for Vernier v0.2

Copy these prompts sequentially into your coding agent (Claude Code, Cursor, Cline, Codex) after dropping `V0_2_SPEC_OVERVIEW_AND_UX.md` and `V0_2_IMPLEMENTATION_ROADMAP.md` into `docs/` of `tanjeetsarkar/vernier`.

Run **one milestone per agent session** and inspect the diff + test output before advancing.

---

## Prompt 1 — Milestone 6 (Semantic Layer & Stability-Ordered Prompts)

> Read `agents.md`, `docs/V0_2_SPEC_OVERVIEW_AND_UX.md` (Section 5), and `docs/V0_2_IMPLEMENTATION_ROADMAP.md` (Milestone 6).
>
> Implement **Milestone 6** on `tanjeetsarkar/vernier`:
> 1. Add `SemanticEntry` to `src/omni_bi/models.py` and the `semantic_entries` SQLite table + CRUD in `src/omni_bi/store/sqlite_knowledge.py` (idempotent migration, zero breaking changes to v0.1 tables).
> 2. Reorder `src/omni_bi/harness/prompts.py` into strict stability order (Static System Rules → Endorsed Semantic Block capped at 4 KB, sorted by `name` → Sorted Dataset Profiles → Thread History → Current Prompt).
> 3. Add the `lookup_semantic` tool plugin, `/v1/semantic` CRUD routes, `POST /v1/runs/{run_id}/endorse`, and `omni-bi semantic import|export` CLI commands.
> 4. Add the **Glossary & Metrics** tab in `web/src/components/SourcesPanel.tsx` and the **Endorse Query** button in `web/src/components/RunCard.tsx`.
> 5. Add unit/integration tests (`test_semantic_store.py`, `test_prompts.py`, `test_semantic_api.py`), sync all docs required by `tests/unit/test_docs.py`, and run `uv run ruff check . && uv run pyright && uv run pytest` plus `cd web && npm run lint && npm run test && npm run build`. Do not start Milestone 7.

---

## Prompt 2 — Milestone 7 (Instant Day-1 Auto-Digest & Starter Chips)

> Read `agents.md`, `docs/V0_2_SPEC_OVERVIEW_AND_UX.md` (Section 3), and `docs/V0_2_IMPLEMENTATION_ROADMAP.md` (Milestone 7).
>
> Implement **Milestone 7**:
> 1. Add `StarterQuestion` and `SourceDigest` to `src/omni_bi/models.py`, `OMNI_AUTO_DIGEST_LLM: bool = False` to `src/omni_bi/config.py`, and the `source_digests` table to `src/omni_bi/store/sqlite_knowledge.py`.
> 2. Implement the fast deterministic Auto-Digest generator in `src/omni_bi/services.py` (dataset profiling → 3–4 bullets + `kpi_strip` view + 4 column-aware starter questions in `< 500 ms`; document digest + hybrid cross-source question if datasets exist). Keep LLM enrichment strictly opt-in with an 8 s timeout fallback.
> 3. Wire digest generation into `POST /v1/ingest` and add `GET /v1/sources/{source_id}/digest` and `GET /v1/workspace/starter-state`.
> 4. Build `web/src/components/EmptyThreadHome.tsx` and render it in `ThreadChat.tsx` whenever a thread has zero runs.
> 5. Add `test_auto_digest.py` and `test_ingest_digest.py`, sync docs for `tests/unit/test_docs.py`, and run the full backend + frontend verification suite. Do not start Milestone 8.

---

## Prompt 3 — Milestone 8 (Progressive Trust Drawer, Provenance & Citation Popovers)

> Read `agents.md`, `docs/V0_2_SPEC_OVERVIEW_AND_UX.md` (Section 4), and `docs/V0_2_IMPLEMENTATION_ROADMAP.md` (Milestone 8).
>
> Implement **Milestone 8**:
> 1. Add `CitedPassage` and `ExecutionProvenance` to `src/omni_bi/models.py` and attach optional `provenance` to `ViewSpec` and `Run`, with an idempotent `ALTER TABLE` migration for existing v0.1 SQLite databases.
> 2. Automatically harvest executed DuckDB SQL, row counts, sampling flags, verbatim passages, and `uncertainty_flags` in `src/omni_bi/harness/dispatch.py` and `engine.py` (never trust LLM self-reported SQL or URLs).
> 3. Build `web/src/components/BottomSheet.tsx` (single non-stacking sheet supporting browser Back + explicit `X` close), `FreshnessStrip.tsx`, and `TrustDrawer.tsx` (*"How was this calculated?"*).
> 4. Upgrade `web/src/components/CitedMarkdown.tsx` with a top source-badge strip and clickable `[N]` pills opening the exact verbatim passage in a desktop popover or mobile `BottomSheet`.
> 5. Add `test_provenance.py`, `test_sqlite_migration.py`, and Vitest tests for `BottomSheet` and `CitedMarkdown`, sync docs for `tests/unit/test_docs.py`, and run the full verification suite. Do not start Milestone 9.

---

## Prompt 4 — Milestone 9 (Mobile-First `ViewSpec`s & Responsive Stack Upgrades)

> Read `agents.md`, `docs/V0_2_SPEC_OVERVIEW_AND_UX.md` (Section 2), and `docs/V0_2_IMPLEMENTATION_ROADMAP.md` (Milestone 9).
>
> Implement **Milestone 9**:
> 1. Extend `ViewKind` and add `KpiStripSpec`, `CardListSpec`, `EgoExplorerSpec`, `AnomalyCardSpec`, and `ComparisonMatrixSpec` in `src/omni_bi/models.py`, plus the 5 corresponding visualizer plugins in `src/omni_bi/plugins/visualizers/` and `create_view.py`.
> 2. Create `KpiStripView.tsx`, `CardListView.tsx`, `EgoExplorerView.tsx`, `AnomalyCardView.tsx`, and `ComparisonMatrixView.tsx` inside `web/src/components/views/`, wrapped in Tailwind 4 `@container` cards in `ViewCanvas.tsx`.
> 3. Upgrade `ChartView.tsx` (`ResizeObserver`, explicit heights, `tooltip.confine = true`, fixed top readout bar below `640px` bypassing `echarts#16454`, scrollable legend chips), `TableView.tsx` (card-list default `< 640px` + sticky-column table toggle via `columnPinning`), `GraphView.tsx` (auto-switch to `EgoExplorerView` `< 768px`), and `App.tsx` (4-tab mobile bottom nav below `768px`).
> 4. Add `test_visualizers_v02.py` and `web/e2e/mobile.spec.ts` (Playwright at `390x844` and `1280x800` asserting zero horizontal overflow, card-to-table toggle, ego-explorer re-centering, and `BottomSheet` close). Sync docs and run the full verification suite.

---

## Prompt 5 — Milestone 10 (End-to-End Verification & Guide Screenshots)

> Read `docs/V0_2_IMPLEMENTATION_ROADMAP.md` (Milestone 10).
>
> Implement **Milestone 10**:
> 1. Add `tests/fixtures/mock_script_v02_mobile.json` and an end-to-end integration test covering CSV + RSS ingest → Auto-Digest → starter chip → endorsed semantic SQL → `kpi_strip` + `chart` + `anomaly_card` → `TrustDrawer` provenance → `Decision` with HITL approval.
> 2. Update `web/e2e/guide.shots.ts` to capture fresh mobile (`390x844`) and desktop screenshots into `docs/images/`.
> 3. Update `docs/user_guide.md`, `docs/developer_guide.md`, `docs/architecture.md`, `docs/core_schemas_and_plugins_spec.md`, and `docs/implementation_roadmap.md` so `tests/unit/test_docs.py` and all backend, frontend, and Playwright e2e tests pass cleanly.

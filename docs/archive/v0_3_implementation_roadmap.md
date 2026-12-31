# V0_3_IMPLEMENTATION_ROADMAP.md — Vernier (`omni-bi`) v0.3 Milestone Plan (M11–M16)

This roadmap picks up directly after **v0.2 (M6–M10)** in `tanjeetsarkar/vernier`. Execute milestones **strictly in order**. Every milestone must pass the global verification gate and Vernier's `tests/unit/test_docs.py` doc-sync test before advancing.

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

## Milestone 11: First-Class Project Layer & Auto-Derived Naming

**Goal:** Scope all work cleanly into Projects with instant creation, automatic work-derived naming (`name_locked` protection on manual rename), and shared-by-reference workspace sources.

### Files to Create / Modify
- **Backend:**
  - `src/omni_bi/models.py`: Add `Project`.
  - `src/omni_bi/store/sqlite_projects.py` (New) & `sqlite_base.py`: Create `projects`, `project_sources`, `project_entities`; idempotent migration adding `project_id DEFAULT 'prj_default'` to `threads`, `runs`, `decisions`, `semantic_entries` and backfilling `prj_default`.
  - `src/omni_bi/services.py`: Implement `maybe_auto_name_project` (Trigger 1 on first ingest/run, Trigger 2 one-time refinement after 3rd run, strict `name_locked` guard).
  - `src/omni_bi/api/routes/projects.py` (New) & `app.py`: Register `/v1/projects` CRUD and `/v1/projects/{id}/sources` link/unlink routes; thread `project_id` query filter cleanly across existing routes (defaulting to `prj_default`).
- **Frontend:**
  - `web/src/components/WorkspaceBar.tsx`: Add Project Switcher dropdown, **New Project** button, inline click-to-rename input, and **Include Global Knowledge** toggle.

### Acceptance Criteria
- `tests/unit/test_projects.py`: Auto-naming fires on first ingest/run; manual rename sets `name_locked=True` and prevents any subsequent auto-rename; v0.2 database migrates cleanly with zero data loss.
- `tests/integration/test_projects_api.py`: Sources linked across two projects share underlying DuckDB/SQLite data without duplicate ingestion; existing v0.1/v0.2 API tests pass unchanged.
- `tests/unit/test_docs.py` passes.

---

## Milestone 12: 4-Tier Compliant Acquisition Pipeline & Paywall/Clip Handling

**Goal:** Make online data acquisition polite, cached, structured-first, and resilient to blocks/SPAs/paywalls without brittle hacks.

### Files to Create / Modify
- `pyproject.toml`: Add `protego`, `hishel`, `extruct` (and optional `[playwright]` extra).
- `src/omni_bi/config.py`: Add `OMNI_CONTACT_USER_AGENT`, `OMNI_PLAYWRIGHT_FALLBACK=False`, and optional BYOK keys (`JINA_API_KEY`, `FIRECRAWL_API_KEY`, `TAVILY_API_KEY`, `EXA_API_KEY`, `OPENALEX_API_KEY`, `NCBI_API_KEY`).
- `src/omni_bi/net/acquisition.py` (New): Implement `AcquisitionPipeline` (per-domain token bucket, `protego` RFC 9309 check, `hishel` SQLite HTTP cache, `Retry-After` parser, `extruct` JSON-LD/OpenGraph extraction, `trafilatura` with `with_metadata=True`, paywall/block classifier for `401/402/403/429`, `cf-mitigated: challenge`, login redirects, and `schema.org isAccessibleForFree: false`, optional Playwright SPA fallback with `page.route` resource abort).
- `src/omni_bi/plugins/ingestors/web_url.py` & `tools/web_fetch.py`: Route through `AcquisitionPipeline`.
- `src/omni_bi/api/routes/ingest.py`: Add `POST /v1/projects/{id}/manual-clip` (pasted HTML, PDF upload, or image drop stamped `acquisition_method="manual_clip"` with SHA-256 blob storage).

### Acceptance Criteria
- `tests/unit/test_acquisition.py`: Verifies `protego` blocks disallowed paths (and `5xx` robots.txt fails closed), `hishel` returns cached response on `304`, `cf-mitigated: challenge` and `isAccessibleForFree: "False"` classify as `blocked`/`paywall` without ingesting error HTML, and `Retry-After` parses both seconds and HTTP-date.
- `tests/integration/test_manual_clip.py`: Dropping HTML/PDF onto a blocked source resolves it locally with verified SHA-256 provenance.
- `tests/unit/test_docs.py` passes.

---

## Milestone 13: Investigative Data Model, `Transform` Protocol & Entity Resolution

**Goal:** Add claim-level `statements`, reified `entity_links`, contradiction tracking, the 5th plugin protocol (`Transform`), and 3-tier reversible Entity Resolution.

### Files to Create / Modify
- `src/omni_bi/models.py`: Add `Statement`, `EntityLink`, `ResolutionJudgement`, `CanvasNode`, `TransformResult`.
- `src/omni_bi/store/sqlite_investigation.py` (New): Create `canonical_entities`, `statements`, `entity_links`, `resolution_judgements`, `canvas_nodes`, `transform_jobs`, `transform_cache`.
- `src/omni_bi/plugins/protocols.py` & `registry.py`: Add `Transform` protocol and auto-discovery from `plugins/transforms/`.
- `src/omni_bi/investigation/resolver.py` (New): Implement 3-tier Entity Resolution (exact IDs → DuckDB token blocking & fuzzy scoring → reversible `resolution_judgements` + Person secondary-disambiguator guardrail + contradiction detector).
- `src/omni_bi/plugins/transforms/` (New): Implement starter transforms: `sec_edgar.py`, `rdap_ct.py`, `healthcare_npi_cms.py`, `wikidata_academic.py`, `local_exiftool.py`, `web_pivot.py`.
- `src/omni_bi/api/routes/investigation.py` (New): Async transform execution (`POST /v1/projects/{id}/transforms/run` + SSE progress), canvas node persistence (`GET/PATCH /v1/projects/{id}/canvas`), entity statements/contradictions, and HITL merge/unmerge (`POST /v1/entities/judgements`).

### Acceptance Criteria
- `tests/unit/test_resolver.py`: Auto-merges `"Apollo Hospitals Ltd"` and `"Apollo Hospital"` when corroborating IDs match; refuses to auto-merge two `"John Smith"` `Person` entities without a secondary disambiguator; removing a `POSITIVE` judgement cleanly unmerges; conflicting `address` statements flag `opinion_state="contested"`.
- `tests/unit/test_transforms.py`: Mocked tests for all 6 starter transforms + TTL cache hit verification + `local_exiftool` offline extraction.
- `tests/unit/test_docs.py` passes.

---

## Milestone 14: Graphical Investigation Board (`elkjs` Auto-Layout & Media Nodes)

**Goal:** Build the interactive visual investigation board ("threads connected to heterogeneous nodes") with automatic anti-hairball layout and clean mobile degradation.

### Files to Create / Modify
- `web/package.json`: Add `elkjs`.
- `web/src/lib/elkWorker.ts` (New): Web Worker running `elkjs` with 4 modes (`layered`, `radial`, `compound` + `disco`, `stress`) respecting `pinned` coordinates.
- `web/src/components/investigation/` (New):
  - `InvestigationBoard.tsx`: `@xyflow/react` canvas with layout-mode switcher, 3-tier semantic zoom (`useViewportStore` boolean selectors), collapsed combos (`> 6` homogeneous leaves), Selective Expand (`> 15` neighbors), Pin-on-Drag, synced `echarts` Time Bar filter, and node context menu (Run Transform / Link / Resolve Conflict / Drop Manual Clip).
  - `EntityNodeCard.tsx`: Heterogeneous node renderer (Person/Org/Facility pill, Photo thumbnail card, Website favicon/snippet card, Blocked/Paywall card with Primary-Source Pivot & Drop Zone, Contradiction badge).
  - `SelectiveExpandSheet.tsx`: Filterable neighbor picker inside `BottomSheet` for supernodes.
- `web/src/App.tsx`: Add **Board** view alongside Research/Canvas/Decisions; below `768px`, default to `EgoExplorerView` + `BottomSheet` with opt-in peek canvas (`nodeDragThreshold={8}`).

### Acceptance Criteria
- `web/e2e/investigation_board.spec.ts` (Playwright at `1280x800` and `390x844`):
  - Switching between `layered`, `radial`, and `grouped` layouts repositions unpinned nodes while keeping pinned nodes fixed.
  - Clicking a `+N` supernode opens `SelectiveExpandSheet` instead of dumping all nodes.
  - Dropping a file onto a `paywall` node clears its blocked badge and displays extracted metadata.
  - Mobile (`390x844`) has zero horizontal overflow and runs transforms cleanly via `BottomSheet`.

---

## Milestone 15: Self-Improving Reflector, Source Telemetry & Adaptation Log

**Goal:** Close the operational learning loop so Vernier queries better, routes smarter, and sharpens judgment across operations—with full auditability and 1-click rollback.

### Files to Create / Modify
- `src/omni_bi/models.py`: Add `ProjectMemoryEntry`, `SourceTelemetry`, `Playbook`, `PlaybookStep`, `AdaptationRecord`, and Decision outcome fields (`review_at`, `outcome_status`, `actual_outcome`, `lessons_learned`).
- `src/omni_bi/store/sqlite_learning.py` (New): Create `project_memory`, `project_memory_fts`, `source_telemetry`, `playbooks`, `adaptations`; idempotent migration adding outcome columns to `decisions`.
- `src/omni_bi/harness/reflector.py` (New): Implement the 5 learning loops (SQL error-recovery auto-apply, `source_telemetry` reliability scoring, HITL-rejection & decision-outcome judgment rule proposals, endorsed-run playbook drafting, 5-run working brief compaction). Enforce strict untrusted-data isolation.
- `src/omni_bi/harness/routing.py` & `prompts.py`: Rank transforms/sources by `reliability_score`; inject active project memory + global approved rules in strict stability order (`<= 2 KB` project memory cap).
- `src/omni_bi/api/routes/learning.py` (New): `/v1/projects/{id}/adaptations`, `/v1/adaptations/{id}/approve`, `/v1/adaptations/{id}/rollback`, `/v1/projects/{id}/playbooks`, `/v1/decisions/{id}/outcome`.
- `web/src/components/LearningDrawer.tsx` (New) & `DecisionsLog.tsx`: Surface pending rule proposals (Approve / Promote Global / Dismiss), active learned rules, source reliability table, playbooks, 1-click Rollback, and Decision Outcome check-in form.

### Acceptance Criteria
- `tests/unit/test_reflector.py`:
  - Failed → recovered `duckdb_sql` run automatically creates an active `sql_pattern` memory entry and logs an `AdaptationRecord`.
  - Rejecting an `ApprovalCard` with a note creates a `pending_approval` judgment rule (never auto-applied without user confirmation).
  - Rolling back an adaptation cleanly restores `before_json` and removes the rule from subsequent prompt injections.
  - `source_telemetry` demotes a domain with `> 80%` block rate in `harness/routing.py`.
- `tests/unit/test_docs.py` passes.

---

## Milestone 16: End-to-End v0.3 Investigation & Self-Improvement Verification

**Goal:** Prove all v0.3 pillars together in a deterministic offline CI scenario, refresh guide screenshots, and sync all documentation.

### Deliverables
- `tests/integration/test_v03_investigation_learning.py`:
  1. Creates a new untitled project → ingests a hospital/company dataset + mock news + local test image → verifies project auto-names itself.
  2. Runs transforms (`healthcare_npi_cms` / `sec_edgar` / `local_exiftool`) → resolves entities & flags a deliberate address contradiction → handles a mocked `paywall` URL via `manual-clip`.
  3. Runs a query that hits a mocked SQL casting error, self-recovers, gets endorsed, and verifies the Reflector writes a `sql_pattern` + draft `Playbook` and uses them on the next run.
  4. Rejects a HITL approval with a note → approves the proposed `judgment_rule` → rolls back one adaptation and verifies clean reversal.
- Refresh `web/e2e/guide.shots.ts` screenshots (desktop + mobile `390x844`) for the Investigation Board, Paywall Manual-Clip Card, and Learning Drawer.
- Update `docs/user_guide.md`, `docs/developer_guide.md`, `docs/architecture.md`, `docs/core_schemas_and_plugins_spec.md`, and `docs/implementation_roadmap.md` so `tests/unit/test_docs.py` passes 100%.

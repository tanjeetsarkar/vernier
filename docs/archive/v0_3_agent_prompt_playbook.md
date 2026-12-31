# V0_3_AGENT_PROMPT_PLAYBOOK.md — Milestone Prompts for Vernier v0.3 (M11–M16)

Place `V0_3_SPEC_PROJECTS_AND_SELF_IMPROVEMENT.md`, `V0_3_SPEC_INVESTIGATION_AND_ACQUISITION.md`, and `V0_3_IMPLEMENTATION_ROADMAP.md` inside `docs/` of `tanjeetsarkar/vernier`. Execute **one milestone per coding-agent session**, verifying all backend, frontend, and `test_docs.py` gates before advancing.

## Prompt 1 — Milestone 11 (Project Layer & Auto-Derived Naming)

> Read `agents.md`, `docs/V0_3_SPEC_PROJECTS_AND_SELF_IMPROVEMENT.md` (Section 2), and `docs/V0_3_IMPLEMENTATION_ROADMAP.md` (Milestone 11).
>
> Implement **Milestone 11**:
> 1. Add `Project` to `src/omni_bi/models.py` and `src/omni_bi/store/sqlite_projects.py` (`projects`, `project_sources`, `project_entities`) with an idempotent migration creating `prj_default` and adding `project_id DEFAULT 'prj_default'` to `threads`, `runs`, `decisions`, and `semantic_entries` with zero data loss.
> 2. Implement the auto-naming lifecycle in `src/omni_bi/services.py` (instant `Untitled Project` create, auto-derive on first ingest/run, one-time refinement after 3rd run, strict `name_locked=True` lock on manual rename).
> 3. Add `src/omni_bi/api/routes/projects.py` (`/v1/projects` CRUD + source linking) and add the Project Switcher, New Project button, inline rename, and Global Knowledge toggle to `web/src/components/WorkspaceBar.tsx`.
> 4. Add `tests/unit/test_projects.py` and `tests/integration/test_projects_api.py`, sync docs for `tests/unit/test_docs.py`, and run `uv run ruff check . && uv run pyright && uv run pytest` + `cd web && npm run lint && npm run test && npm run build`. Do not start Milestone 12.

## Prompt 2 — Milestone 12 (4-Tier Compliant Acquisition Pipeline & Manual Clip)

> Read `agents.md`, `docs/V0_3_SPEC_INVESTIGATION_AND_ACQUISITION.md` (Section 4), and `docs/V0_3_IMPLEMENTATION_ROADMAP.md` (Milestone 12).
>
> Implement **Milestone 12**:
> 1. Add `protego`, `hishel`, and `extruct` to `pyproject.toml` (plus optional `[playwright]` extra) and add `OMNI_CONTACT_USER_AGENT`, `OMNI_PLAYWRIGHT_FALLBACK=False`, and BYOK keys to `src/omni_bi/config.py`.
> 2. Build `src/omni_bi/net/acquisition.py` implementing the 4-tier waterfall: `protego` RFC 9309 check (`5xx` fails closed), `hishel` SQLite HTTP caching, per-domain token-bucket rate limiting, `Retry-After` (seconds + HTTP-date), `extruct` structured-data-first extraction, `trafilatura` (`with_metadata=True`), paywall/block classification (`401/402/403/429`, `cf-mitigated: challenge`, login redirects, `schema.org isAccessibleForFree: false`), and opt-in Playwright SPA fallback with `page.route` resource blocking.
> 3. Route `web_url.py` and `web_fetch.py` through `AcquisitionPipeline`, and add `POST /v1/projects/{id}/manual-clip` supporting pasted HTML, PDF upload, or screenshot drop stamped `acquisition_method="manual_clip"`.
> 4. Add `tests/unit/test_acquisition.py` and `tests/integration/test_manual_clip.py`, sync docs for `tests/unit/test_docs.py`, and run the full verification suite. Do not start Milestone 13.

## Prompt 3 — Milestone 13 (Investigative Data Model, `Transform` Protocol & Entity Resolution)

> Read `agents.md`, `docs/V0_3_SPEC_INVESTIGATION_AND_ACQUISITION.md` (Sections 1 & 2), and `docs/V0_3_IMPLEMENTATION_ROADMAP.md` (Milestone 13).
>
> Implement **Milestone 13**:
> 1. Add `Statement`, `EntityLink`, `ResolutionJudgement`, `CanvasNode`, and `TransformResult` to `src/omni_bi/models.py` and create `src/omni_bi/store/sqlite_investigation.py`.
> 2. Add the 5th plugin protocol `Transform` to `src/omni_bi/plugins/protocols.py` and auto-discovery in `registry.py`.
> 3. Build `src/omni_bi/investigation/resolver.py` (3-tier resolution: exact IDs → DuckDB token blocking & fuzzy scoring → reversible `resolution_judgements`, mandatory secondary disambiguator for `Person` auto-merges, and contradiction flagging).
> 4. Implement the 6 starter transforms in `src/omni_bi/plugins/transforms/` (`sec_edgar.py`, `rdap_ct.py`, `healthcare_npi_cms.py`, `wikidata_academic.py`, `local_exiftool.py`, `web_pivot.py`) and register async transform + canvas + judgement routes in `src/omni_bi/api/routes/investigation.py`.
> 5. Add `tests/unit/test_resolver.py` and `tests/unit/test_transforms.py`, sync docs for `tests/unit/test_docs.py`, and run the full verification suite. Do not start Milestone 14.

## Prompt 4 — Milestone 14 (Graphical Investigation Board & `elkjs` Auto-Layout)

> Read `agents.md`, `docs/V0_3_SPEC_INVESTIGATION_AND_ACQUISITION.md` (Section 3), and `docs/V0_3_IMPLEMENTATION_ROADMAP.md` (Milestone 14).
>
> Implement **Milestone 14**:
> 1. Add `elkjs` to `web/package.json` and build `web/src/lib/elkWorker.ts` supporting `layered`, `radial`, `compound` + `disco`, and `stress` modes while preserving `pinned` node coordinates.
> 2. Build `web/src/components/investigation/InvestigationBoard.tsx`, `EntityNodeCard.tsx` (heterogeneous cards for Person/Org/Facility/Photo/Website/Document/Paywall-Blocked with Manual-Clip drop zone and Contradiction badges), and `SelectiveExpandSheet.tsx` (`> 15` neighbors).
> 3. Implement 3-tier semantic zoom via `useViewportStore` boolean selectors, collapsed combos (`> 6` homogeneous leaves), epistemic edge styles (solid/dashed/dotted/red-contradiction), synced `echarts` Time Bar filter, and mobile (`< 768px`) degradation to `EgoExplorerView` + `BottomSheet` with `nodeDragThreshold={8}`.
> 4. Add `web/e2e/investigation_board.spec.ts` (Playwright at `1280x800` and `390x844`), sync docs, and run the full backend + frontend + Playwright suite. Do not start Milestone 15.

## Prompt 5 — Milestone 15 (Self-Improving Reflector, Telemetry & Adaptation Log)

> Read `agents.md`, `docs/V0_3_SPEC_PROJECTS_AND_SELF_IMPROVEMENT.md` (Section 3), and `docs/V0_3_IMPLEMENTATION_ROADMAP.md` (Milestone 15).
>
> Implement **Milestone 15**:
> 1. Add `ProjectMemoryEntry`, `SourceTelemetry`, `Playbook`, `PlaybookStep`, `AdaptationRecord`, and Decision outcome fields to `src/omni_bi/models.py` and create `src/omni_bi/store/sqlite_learning.py` (plus idempotent migration on `decisions`).
> 2. Build `src/omni_bi/harness/reflector.py` implementing all 5 learning loops with strict untrusted-data isolation and the auto-apply vs. HITL-proposed split (SQL error-recovery & source weights auto-apply; judgment rules & global promotions require 1-click user approval).
> 3. Wire `source_telemetry` ranking into `harness/routing.py` and stability-ordered project/global memory injection (`<= 2 KB` project memory cap) into `harness/prompts.py`.
> 4. Add `src/omni_bi/api/routes/learning.py` (adaptations list/approve/rollback, playbooks, decision outcomes) and build `web/src/components/LearningDrawer.tsx` + outcome logging in `DecisionsLog.tsx`.
> 5. Add `tests/unit/test_reflector.py`, sync docs for `tests/unit/test_docs.py`, and run the full verification suite. Do not start Milestone 16.

## Prompt 6 — Milestone 16 (End-to-End v0.3 Verification & Docs Sync)

> Read `docs/V0_3_IMPLEMENTATION_ROADMAP.md` (Milestone 16).
>
> Implement **Milestone 16**:
> 1. Build `tests/integration/test_v03_investigation_learning.py` verifying the full offline loop: untitled project auto-naming → mixed ingest + transforms → entity resolution & contradiction flagging → paywall manual-clip resolution → SQL self-recovery memory + draft playbook → HITL rejection judgment rule proposal + approval + 1-click rollback.
> 2. Update `web/e2e/guide.shots.ts` to capture desktop and mobile (`390x844`) screenshots of the Investigation Board, Paywall Manual-Clip Card, and Learning Drawer into `docs/images/`.
> 3. Update `docs/user_guide.md`, `docs/developer_guide.md`, `docs/architecture.md`, `docs/core_schemas_and_plugins_spec.md`, and `docs/implementation_roadmap.md` so `tests/unit/test_docs.py` and all backend, frontend, and Playwright tests pass cleanly.

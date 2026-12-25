# Vernier v1.1 — Low-Reasoning Model (Helium / Hydrogen) Agent Prompt Playbook

**Purpose:** Atomic, drift-proof prompts for executing Milestones **M6 through M10** on top of Vernier v1.0 (`main`).  
**How to Use:** Paste the **v1.1 System Preamble** at the top of every prompt. Run **one prompt per turn** and verify exit code `0` before moving on.

---

## Global v1.1 System Preamble (Include in Every Prompt)

```text
You are implementing a single bounded v1.1 task for Vernier (Omni-BI).
STRICT RULES — DO NOT VIOLATE:
1. Only create or modify the exact files listed in "FILES TO TOUCH". Never touch unrelated files.
2. Follow the exact schemas, routes, layout rules, and Tailwind v4 tokens in:
   - docs/v1_1_spec_intelligence_engine.md
   - docs/v1_1_spec_ux_ontology_and_extensions.md
3. Never overwrite a LivingReport on follow-up turns; always apply incremental ReportPatch operations.
4. Never render raw document/snippet nodes on OntologyCanvas; cap default visible nodes at 25.
5. Keep strictly 3 top-level nav tabs in WorkspaceBar.tsx (Workspace, Data, Actions) plus the Extensions icon button.
6. Enforce fixed token budgets in ContextManager (<=700 Project State, <=500 Rolling Thread Memory).
7. Write focused unit tests for every new module before finishing.
```

---

## Milestone 6 Prompts — Research Packs & Multi-Facet Planner

### Prompt M6.1 — Alembic Migration & Built-in Research Packs
- **READ FIRST:** `alembic/versions/`, `src/omni_bi/plugins/registry.py`, `docs/v1_1_spec_intelligence_engine.md` (Sections 2 & 3.1)
- **FILES TO TOUCH:** `alembic/versions/0003_v1_1_intelligence_layer.py` (new), `src/omni_bi/plugins/packs.py` (new), `tests/test_research_packs.py` (new)
- **TASK:** Create migration `0003_v1_1_intelligence_layer.py` adding tables `living_reports`, `report_versions`, `ontology_nodes`, `ontology_edges`, `thread_memory`, and `research_packs`. Implement `ResearchPack` and `BUILTIN_PACKS` (`general`, `pharma_medicine`, `software_tech`, `finance_market`) plus `select_pack_for_query(query, packs)` in `packs.py`. Write unit tests verifying keyword matching for medicine, software, company, and general fallback queries.
- **VERIFY:** `uv run pytest tests/test_research_packs.py && uv run ruff check src/omni_bi/plugins/packs.py`

### Prompt M6.2 — Multi-Facet Research Planner
- **READ FIRST:** `src/omni_bi/harness/web_organizer.py`, `src/omni_bi/harness/events.py`, `src/omni_bi/plugins/packs.py`, `docs/v1_1_spec_intelligence_engine.md` (Section 3.2)
- **FILES TO TOUCH:** `src/omni_bi/harness/research_planner.py` (new), `src/omni_bi/harness/events.py` (edit), `tests/test_research_planner.py` (new)
- **TASK:** Add SSE event types `research_plan_ready`, `facet_completed`, `ontology_updated`, and `report_patched` to `events.py`. Implement `ResearchPlanner` that: (1) checks local project documents/datasets/covered facets first, (2) selects a `ResearchPack`, (3) builds 4–5 facet queries for uncovered angles, (4) runs up to 3 concurrent facet fetches via `web_organizer`, and (5) tags ingested sources with `facet_id`. Write unit tests with mocked search verifying local facets are skipped and missing facets are fetched in parallel.
- **VERIFY:** `uv run pytest tests/test_research_planner.py && uv run pyright src/omni_bi/harness/research_planner.py`

---

## Milestone 7 Prompts — Living Report & Patcher

### Prompt M7.1 — Report Models, Deterministic Patcher & SQLite Store
- **READ FIRST:** `src/omni_bi/store/sqlite_working_brief.py`, `src/omni_bi/store/base.py`, `docs/v1_1_spec_intelligence_engine.md` (Section 4)
- **FILES TO TOUCH:** `src/omni_bi/reports/__init__.py`, `src/omni_bi/reports/models.py`, `src/omni_bi/reports/patcher.py`, `src/omni_bi/store/sqlite_reports.py`, `src/omni_bi/store/base.py`, `tests/test_report_patcher.py`
- **TASK:** Implement `BlockKind`, `ReportBlock`, `LivingReport`, and `ReportPatch` in `models.py`. Implement pure-Python `apply_report_patches(report, patches)` (handling `append_block`, `update_block`, `upsert_matrix_row`, `remove_block`, incrementing `version`, setting `updated_in_version`) plus `export_report_markdown(report)` in `patcher.py`. Add SQLite persistence in `sqlite_reports.py`. Write tests verifying Turn 1 creation, Turn 2 patch to `v2`, and Markdown export.
- **VERIFY:** `uv run pytest tests/test_report_patcher.py`

### Prompt M7.2 — Report Routes & Harness Wiring
- **READ FIRST:** `src/omni_bi/harness/engine.py`, `src/omni_bi/api/app.py`, `src/omni_bi/reports/patcher.py`, `docs/v1_1_spec_intelligence_engine.md` (Sections 4 & 7)
- **FILES TO TOUCH:** `src/omni_bi/api/routes/reports.py` (new), `src/omni_bi/api/app.py` (edit), `src/omni_bi/harness/engine.py` (edit), `tests/test_living_report_e2e.py` (new)
- **TASK:** Implement `GET /v1/projects/{id}/report`, `GET /v1/projects/{id}/report/versions`, and `POST /v1/projects/{id}/report/export`. Update `HarnessEngine.run()` to create an initial multi-block `LivingReport` on Turn 1 (at least `executive_summary`, `kpi_strip`, `comparison_matrix` or `chart`, `pros_cons`) and apply incremental `ReportPatch`es on follow-up turns, emitting `report_patched`. Write a 2-turn mock LLM test verifying `v1 -> v2` preservation.
- **VERIFY:** `uv run pytest tests/test_living_report_e2e.py`

---

## Milestone 8 Prompts — Ontology Pipeline & 3-Tier Context Manager

### Prompt M8.1 — Ontology Schema, Extractor, Resolver & API
- **READ FIRST:** `src/omni_bi/investigation/resolver.py`, `src/omni_bi/store/duckdb_entities.py`, `docs/v1_1_spec_intelligence_engine.md` (Section 5)
- **FILES TO TOUCH:** `src/omni_bi/ontology/__init__.py`, `src/omni_bi/ontology/schema.py`, `src/omni_bi/ontology/extractor.py`, `src/omni_bi/ontology/resolver.py`, `src/omni_bi/store/sqlite_ontology.py`, `src/omni_bi/api/routes/ontology.py`, `src/omni_bi/api/app.py`, `tests/test_ontology_pipeline.py`
- **TASK:** Implement `OntologyNode`, `OntologyEdge`, strict JSON triple extractor (`<=8` triples/batch, coercing unknown types to pack defaults), canonical alias deduplication in `resolver.py`, top-25 centrality ranking, and `GET /v1/projects/{id}/ontology` + `POST /v1/projects/{id}/ontology/{node_id}/expand`. Write tests verifying alias merge, cross-project bridging, and 25-node cap.
- **VERIFY:** `uv run pytest tests/test_ontology_pipeline.py`

### Prompt M8.2 — 3-Tier Persistent Context Manager
- **READ FIRST:** `src/omni_bi/harness/prompts.py`, `src/omni_bi/harness/engine.py`, `docs/v1_1_spec_intelligence_engine.md` (Section 6)
- **FILES TO TOUCH:** `src/omni_bi/harness/context_manager.py` (new), `src/omni_bi/harness/engine.py` (edit), `tests/test_context_manager.py` (new)
- **TASK:** Implement `ContextManager.build_prompt_context(project_id, thread_id, user_query)` assembling: Tier 1 Project Intelligence State (`<=700` approx tokens: report outline, covered facets, top 15 ontology entities/edges, DuckDB tables) + Tier 2 Rolling Thread Memory (`<=500` approx tokens: compressed `thread_memory` + last 3 turns). Add automatic compression after every 4th turn. Test that a brand-new thread in the same project still receives full Tier 1 report + ontology context.
- **VERIFY:** `uv run pytest tests/test_context_manager.py && uv run pyright src/omni_bi/harness/context_manager.py`

---

## Milestone 9 Prompts — `ReportCanvas` & Focal `OntologyCanvas` UI

### Prompt M9.1 — Living `ReportCanvas` & `ProsConsCard`
- **READ FIRST:** `web/src/components/WorkspaceSplit.tsx`, `web/src/components/ViewCanvas.tsx`, `web/src/api/types.ts`, `docs/v1_1_spec_ux_ontology_and_extensions.md` (Section 2)
- **FILES TO TOUCH:** `web/src/api/reportTypes.ts` (new), `web/src/components/views/ProsConsCard.tsx` (new), `web/src/components/ReportCanvas.tsx` (new), `web/src/components/WorkspaceSplit.tsx` (edit)
- **TASK:** Implement `ProsConsCard.tsx` (2-column green/red left-bordered card) and `ReportCanvas.tsx` rendering all `BlockKind`s in a responsive 12-col editorial grid, with version dropdown (`v1..vN`), Export button, `"Updated in vN"` brass badge on patched blocks, and per-block `Verify` trigger. Set `Report` as the default mode in `WorkspaceSplit.tsx` and render the live Research Plan Checklist in `AnalysisRail`.
- **VERIFY:** `cd web && npm run typecheck && npm run lint && npm run build`

### Prompt M9.2 — Focal Radial `OntologyCanvas`
- **READ FIRST:** `web/src/components/investigation/InvestigationBoard.tsx`, `web/src/components/investigation/NodeDetails.tsx`, `docs/v1_1_spec_ux_ontology_and_extensions.md` (Section 3)
- **FILES TO TOUCH:** `web/src/components/investigation/OntologyNodeCard.tsx` (new), `web/src/components/investigation/OntologyCanvas.tsx` (new), `web/src/components/investigation/NodeDetails.tsx` (edit), `web/src/components/WorkspaceSplit.tsx` (edit)
- **TASK:** Implement `OntologyCanvas.tsx` using `@xyflow/react` + radial/concentric positioning (`Subject` at center, Ring 1 competitors/orgs/attributes, Ring 2 strengths/risks/metrics, max 25 nodes), floating type filter pills (`All`, `Competitors`, `Pros & Cons`, `Ecosystem`, `Cross-Topic`), and labeled directed edges. Update `NodeDetails.tsx` to show `evidence_quote` snippets and a `"Research deeper on this entity"` button calling `POST /v1/projects/{id}/ontology/{node_id}/expand`.
- **VERIFY:** `cd web && npm run typecheck && npm run lint && npm run test && npm run build`

---

## Milestone 10 Prompts — Visible Extensions Catalog

### Prompt M10.1 — Extensions & Custom Packs API
- **READ FIRST:** `src/omni_bi/api/routes/plugins.py`, `src/omni_bi/plugins/mcp_adapter.py`, `src/omni_bi/plugins/packs.py`, `docs/v1_1_spec_intelligence_engine.md` (Section 7)
- **FILES TO TOUCH:** `src/omni_bi/api/routes/extensions.py` (new), `src/omni_bi/api/app.py` (edit), `tests/test_extensions_api.py` (new)
- **TASK:** Implement `GET /v1/extensions` (unified plain-English status of Research Packs, Connectors, MCP servers, and Actions), `PUT /v1/extensions/packs/{pack_id}` (toggle/update), `POST /v1/extensions/packs` (create custom pack), and `POST /v1/extensions/mcp/test` (probe MCP server and list tools). Write unit tests covering custom pack creation and toggle persistence.
- **VERIFY:** `uv run pytest tests/test_extensions_api.py`

### Prompt M10.2 — `ExtensionsCatalog.tsx` & Just-in-Time Suggestions
- **READ FIRST:** `web/src/components/WorkspaceBar.tsx`, `web/src/components/WorkspaceSplit.tsx`, `docs/v1_1_spec_ux_ontology_and_extensions.md` (Section 4)
- **FILES TO TOUCH:** `web/src/components/ExtensionsCatalog.tsx` (new), `web/src/components/WorkspaceBar.tsx` (edit), `web/src/components/WorkspaceSplit.tsx` (edit)
- **TASK:** Build `ExtensionsCatalog.tsx` with 4 clean sections (`Research Packs`, `Data Connectors`, `External Tools (MCP)`, `Actions & Alerts`), toggle switches, `"Create Custom Pack"` modal, and `"Connect MCP Server + Test"` form. Add the subtle Extensions plug icon button in `WorkspaceBar.tsx` (do not add a 4th top-level nav tab). Add the dismissible domain-pack suggestion pill in `AnalysisRail`.
- **VERIFY:** `cd web && npm run typecheck && npm run lint && npm run build && npm run test`

---

## v1.1 Drift Self-Check Checklist

- [ ] Does a broad topic query automatically check local knowledge first, then plan 4–6 facets? Must be **Yes**.
- [ ] Does Turn 1 produce a multi-block `LivingReport`, and does Turn 2 patch it (`v1 -> v2`) without wiping prior sections? Must be **Yes**.
- [ ] Does `OntologyCanvas` display typed domain entities & labeled relationships capped at 25 nodes (not raw document hairballs)? Must be **Yes**.
- [ ] Does starting a new thread in the same project preserve Tier 1 report + ontology context? Must be **Yes**.
- [ ] Are Research Packs, Connectors, MCP tools, and Actions discoverable and toggleable in the UI via `ExtensionsCatalog`? Must be **Yes**.

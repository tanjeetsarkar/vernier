# Vernier v1.1 — Phased Implementation Roadmap (M6–M10)

**Status:** Execution Plan (continues directly after v1.0 Milestones M1–M5 on `main`)  
**Rule for Builders:** Execute **M6 -> M7 -> M8 -> M9 -> M10** strictly in order. Do not advance until every command in the milestone Verification Gate exits with code `0`.

---

## Milestone Overview

| Milestone | Theme | Core Deliverables | Exit Gate |
| :--- | :--- | :--- | :--- |
| **M6** | Research Packs & Multi-Facet Planner | `plugins/packs.py`, `harness/research_planner.py`, Alembic `0003_v1_1_intelligence_layer`, local-first + 4–6 facet parallel web acquisition | Broad query produces 4–6 facets, checks local first, builds comparison table |
| **M7** | Living Report & Incremental Patcher | `reports/models.py`, `reports/patcher.py`, `store/sqlite_reports.py`, `api/routes/reports.py`, `report_patched` SSE | Multi-block report created on Turn 1 and cleanly patched to `v2` on Turn 2 |
| **M8** | Domain Ontology & 3-Tier Context Manager | `ontology/schema.py`, `extractor.py`, `resolver.py`, `store/sqlite_ontology.py`, `harness/context_manager.py`, `api/routes/ontology.py` | Triples extracted, deduplicated, ranked (<=25), context stays within token budget across threads |
| **M9** | `ReportCanvas` & Focal `OntologyCanvas` UI | `ReportCanvas.tsx`, `ProsConsCard.tsx`, `OntologyCanvas.tsx`, `OntologyNodeCard.tsx`, updated `WorkspaceSplit.tsx` & `NodeDetails.tsx` | Desktop + mobile build, typecheck, unit & Playwright tests pass |
| **M10** | Visible Extensions Catalog & Deep-Expand Loop | `api/routes/extensions.py`, `ExtensionsCatalog.tsx`, Custom Pack form, MCP test UI, "Research deeper on entity" end-to-end flow | Full E2E flow from Ask -> Multi-Facet -> Living Report -> Ontology Expand -> Extensions toggle passes |

---

## M6: Research Packs & Multi-Facet Planner

- **M6.1 — Schema Migration & Packs Registry:** Add Alembic migration `0003_v1_1_intelligence_layer.py` (`living_reports`, `report_versions`, `ontology_nodes`, `ontology_edges`, `thread_memory`, `research_packs`). Implement `src/omni_bi/plugins/packs.py` with the 4 built-in `ResearchPack`s (`general`, `pharma_medicine`, `software_tech`, `finance_market`).
- **M6.2 — Multi-Facet Planner:** Implement `src/omni_bi/harness/research_planner.py` (local coverage check -> pack selection -> 4–6 facet queries -> semaphore-bounded parallel `web_organizer` fetch -> comparison Parquet extraction) and emit `research_plan_ready` + `facet_completed` SSE events.

### Verification Gate M6
```bash
uv run pytest tests/test_research_packs.py tests/test_research_planner.py
uv run ruff check src/ tests/ && uv run pyright src/omni_bi/plugins/packs.py src/omni_bi/harness/research_planner.py
```

---

## M7: Living Report & Incremental Patching Engine

- **M7.1 — Report Models, Patcher & Store:** Create `src/omni_bi/reports/models.py`, `src/omni_bi/reports/patcher.py` (`apply_report_patches`, `export_report_markdown`, `export_report_html`), and `src/omni_bi/store/sqlite_reports.py`.
- **M7.2 — Report API & Harness Integration:** Create `src/omni_bi/api/routes/reports.py` (`GET /v1/projects/{id}/report`, `/versions`, `POST /export`). Wire initial multi-block synthesis and follow-up `ReportPatch` emission into `src/omni_bi/harness/engine.py`.

### Verification Gate M7
```bash
uv run pytest tests/test_report_patcher.py tests/test_living_report_e2e.py
uv run ruff check src/ tests/
```

---

## M8: Domain Ontology & 3-Tier Context Manager

- **M8.1 — Ontology Schema, Extractor & Resolver:** Create `src/omni_bi/ontology/schema.py`, `extractor.py` (strict JSON triple extraction), `resolver.py` (alias dedup, cross-project bridging, top-25 centrality ranker), `src/omni_bi/store/sqlite_ontology.py`, and `src/omni_bi/api/routes/ontology.py`.
- **M8.2 — 3-Tier Context Manager:** Create `src/omni_bi/harness/context_manager.py` (Tier 1 Project Intelligence State `<=700` tokens, Tier 2 Rolling Thread Summary + last 3 turns `<=500` tokens, Tier 3 Turn Evidence). Wire into `harness/engine.py` and `harness/prompts.py`.

### Verification Gate M8
```bash
uv run pytest tests/test_ontology_pipeline.py tests/test_context_manager.py
uv run pyright src/omni_bi/ontology/ src/omni_bi/harness/context_manager.py
```

---

## M9: `ReportCanvas` & Focal `OntologyCanvas` UI

- **M9.1 — Living Report UI:** Build `web/src/components/ReportCanvas.tsx` and `web/src/components/views/ProsConsCard.tsx` with version pill, export dropdown, and `Updated in vN` highlights. Update `InsightStage` inside `WorkspaceSplit.tsx` to default to `Report`.
- **M9.2 — Focal Radial Ontology UI:** Build `web/src/components/investigation/OntologyCanvas.tsx` and `OntologyNodeCard.tsx` (radial focal layout, max 25 nodes, type filter pills, labeled directed edges). Update `NodeDetails.tsx` with source quotes and `"Research deeper on entity"` trigger.

### Verification Gate M9
```bash
cd web && npm run typecheck && npm run lint && npm run test && npm run build
```

---

## M10: Visible Extensions Catalog & Deep-Expand Loop

- **M10.1 — Extensions API:** Implement `src/omni_bi/api/routes/extensions.py` (`GET /v1/extensions`, `PUT /v1/extensions/packs/{pack_id}`, `POST /v1/extensions/packs`, `POST /v1/extensions/mcp/test`).
- **M10.2 — Extensions Catalog UI & Just-in-Time Suggestions:** Build `web/src/components/ExtensionsCatalog.tsx` (4 plain-English categories + Custom Pack modal + MCP test form), wire the subtle plug icon in `WorkspaceBar.tsx`, and add the dismissible domain-pack suggestion pill in `AnalysisRail`.

### Verification Gate M10
```bash
uv run pytest tests/test_extensions_api.py
cd web && npm run typecheck && npm run lint && npm run build && npm run e2e
```

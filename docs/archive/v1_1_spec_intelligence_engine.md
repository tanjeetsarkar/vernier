# Vernier v1.1 — Intelligence Engine Technical Specification

**Status:** Normative Build Specification (builds on `main` after v1.0 M1–M5)  
**Scope:** Multi-Facet Research Planner, Living Multi-Block Report & Patcher, Domain Ontology & Entity-Relationship Pipeline, 3-Tier Context Manager, and Research Packs / Extensions Registry.  
**Target Builders:** Implementation engineers and low-reasoning coding models (Helium / Hydrogen class). Follow every schema, file path, and state transition verbatim.

---

## 1. Non-Negotiable v1.1 Invariants (Anti-Drift Rules)

1. **Local Knowledge First, Always:** Before issuing any web search, the planner MUST probe existing SQLite documents, DuckDB Silver/Gold tables, `LivingReport` sections, and Ontology entities for the active project.
2. **Multi-Facet Breadth Before Synthesis:** Any broad or exploratory topic query MUST produce a `ResearchPlan` with **4 to 6 orthogonal facets** (e.g., overview, data/benchmarks, competitors/alternatives, reviews/sentiment, pros/cons) and gather evidence per missing facet before drafting the report.
3. **Living Report Over Single Charts:** Every research topic owns a persistent, versioned `LivingReport` containing **multiple coordinated blocks** (narrative, KPIs, charts, comparison matrix, pros/cons). Follow-up turns MUST apply incremental `ReportPatch` operations—never overwrite the entire report from scratch.
4. **Typed Ontology Over Raw Evidence Hairballs:** The default graph stores **typed domain entities and directed semantic relationships** (`COMPETES_WITH`, `MADE_BY`, `HAS_STRENGTH`, `HAS_RISK`, etc.) deduplicated across turns and projects. Raw document/snippet nodes are NOT rendered on the ontology canvas; they live in `NodeDetails` provenance.
5. **Fixed-Budget 3-Tier Context:** Every LLM call MUST build its prompt via `ContextManager.build_prompt_context()` enforcing fixed token budgets (`<= 700` tokens Project State + `<= 500` tokens Rolling Thread Memory + On-Demand Retrieval) so small models never lose context across turns or threads.
6. **Backward Compatibility:** Do not break existing v1.0 `/v1/pipelines/*`, `/v1/approvals/*`, `/healthz`, `/readyz`, or `sql_guard.py` read-only DuckDB isolation.

---

## 2. Target File Additions & Modifications (`src/omni_bi/`)

```text
src/omni_bi/
├── reports/                            # NEW: Living multi-block report engine
│   ├── __init__.py
│   ├── models.py                       # LivingReport, ReportBlock, ReportPatch, BlockKind
│   └── patcher.py                      # Pure-Python deterministic patch applier + MD/HTML export
├── ontology/                           # NEW: Typed entity-relationship intelligence graph
│   ├── __init__.py
│   ├── schema.py                       # Core EntityType, RelationType, OntologyNode/Edge
│   ├── extractor.py                    # Lightweight JSON triple extractor (small-model safe)
│   └── resolver.py                     # Canonical alias dedup, cross-topic linking, top-N ranker
├── plugins/
│   └── packs.py                        # NEW: Built-in & custom ResearchPack registry
├── harness/
│   ├── research_planner.py             # NEW: Local-first check + archetype + 4-6 facet planner
│   ├── context_manager.py              # NEW: 3-tier token-budgeted persistent context manager
│   ├── engine.py                       # UPDATE: Wire Planner -> Facets -> Ontology -> ReportPatch
│   └── events.py                       # UPDATE: Add research_plan_ready, facet_completed,
│                                       #         ontology_updated, report_patched SSE events
├── store/
│   ├── base.py                         # UPDATE: Add Report, Ontology, Pack, ThreadSummary methods
│   ├── sqlite_reports.py               # NEW: Versioned living_reports & report_patches tables
│   └── sqlite_ontology.py              # NEW: Typed ontology_nodes & ontology_edges tables
└── api/routes/
    ├── reports.py                      # NEW: GET/POST /v1/projects/{id}/report, versions, export
    ├── ontology.py                     # NEW: GET /v1/projects/{id}/ontology, node details, expand
    └── extensions.py                   # NEW: GET/PUT /v1/extensions, ResearchPacks, MCP test
```

Add Alembic migration `alembic/versions/0003_v1_1_intelligence_layer.py` creating tables: `living_reports`, `report_versions`, `ontology_nodes`, `ontology_edges`, `thread_memory`, and `research_packs`.

---

## 3. Research Packs & Multi-Facet Research Planner

### 3.1 Built-in Research Packs (`src/omni_bi/plugins/packs.py`)

A `ResearchPack` bundles **default research facets** + **domain entity types** + **optional transform suggestions**. Users can enable, disable, or create custom packs from the UI.

```python
from pydantic import BaseModel, Field


class ResearchPack(BaseModel):
    pack_id: str
    name: str
    description: str
    trigger_keywords: list[str]
    default_facets: list[str]
    entity_types: list[str]
    relation_types: list[str]
    suggested_transforms: list[str] = Field(default_factory=list)
    enabled: bool = True
    is_builtin: bool = True


BUILTIN_PACKS: list[ResearchPack] = [
    ResearchPack(
        pack_id="general",
        name="General Intelligence",
        description="Broad multi-angle research for any subject, market, or concept.",
        trigger_keywords=[],
        default_facets=[
            "Overview & Core Definition",
            "Key Metrics & Quantitative Data",
            "Alternatives & Competitors",
            "User Sentiment & Reviews",
            "Pros, Cons & Risks",
        ],
        entity_types=["Subject", "Organization", "Competitor", "Attribute", "Strength", "Risk", "Metric", "Person"],
        relation_types=["COMPETES_WITH", "ALTERNATIVE_TO", "MADE_BY", "HAS_STRENGTH", "HAS_RISK", "MEASURED_BY", "RELATED_TO"],
    ),
    ResearchPack(
        pack_id="pharma_medicine",
        name="Medicine & Healthcare",
        description="Clinical evidence, active ingredients, alternatives, side effects, and patient reviews.",
        trigger_keywords=["medicine", "drug", "tablet", "mg", "dosage", "therapy", "vaccine", "supplement"],
        default_facets=[
            "Overview & Mechanism of Action",
            "Clinical Efficacy & Regulatory Data",
            "Competing Medicines & Generics",
            "Patient & Clinician Reviews",
            "Side Effects, Contraindications & Pros/Cons",
        ],
        entity_types=["Subject", "Organization", "Competitor", "Ingredient", "Strength", "Risk", "Metric"],
        relation_types=["CONTAINS", "MADE_BY", "COMPETES_WITH", "ALTERNATIVE_TO", "TREATS", "HAS_RISK", "HAS_STRENGTH"],
        suggested_transforms=["healthcare_npi_cms", "wikidata_academic"],
    ),
    ResearchPack(
        pack_id="software_tech",
        name="Software & SaaS",
        description="Architecture, benchmarks, competing tools, pricing tiers, and developer reviews.",
        trigger_keywords=["software", "saas", "app", "framework", "database", "library", "tool", "platform", "api"],
        default_facets=[
            "Overview & Core Capabilities",
            "Benchmarks, Datasets & Performance",
            "Similar Software & Competitors",
            "Pricing & Ecosystem Integrations",
            "Developer Reviews, Pros & Cons",
        ],
        entity_types=["Subject", "Organization", "Competitor", "Feature", "Strength", "Risk", "Metric"],
        relation_types=["MADE_BY", "COMPETES_WITH", "ALTERNATIVE_TO", "INTEGRATES_WITH", "HAS_FEATURE", "HAS_STRENGTH", "HAS_RISK", "OUTPERFORMS"],
        suggested_transforms=["web_pivot"],
    ),
    ResearchPack(
        pack_id="finance_market",
        name="Companies & Markets",
        description="Business model, financial metrics, competitors, filings, and market risks.",
        trigger_keywords=["company", "stock", "revenue", "market", "competitor", "earnings", "startup", "valuation"],
        default_facets=[
            "Business Model & Overview",
            "Financial Metrics & Market Data",
            "Key Competitors & Market Share",
            "Recent News & Analyst Sentiment",
            "Strategic Strengths & Risks",
        ],
        entity_types=["Subject", "Organization", "Competitor", "Product", "Strength", "Risk", "Metric", "Person"],
        relation_types=["COMPETES_WITH", "OWNS", "LED_BY", "HAS_STRENGTH", "HAS_RISK", "MEASURED_BY"],
        suggested_transforms=["sec_edgar", "rdap_ct"],
    ),
]
```

### 3.2 Multi-Facet Planner Flow (`src/omni_bi/harness/research_planner.py`)

Implement `ResearchPlanner.plan(query, project_id, context)`:
1. **Local Coverage Audit:** Query `MetadataStore` (documents, datasets, `living_reports.covered_facets`, and `ontology_nodes`). Mark any facet already backed by `>= 2` fresh local sources as `status="covered_locally"`.
2. **Pack Selection:** Match `query` against enabled `ResearchPack.trigger_keywords` (falling back to `"general"`, or asking the LLM to pick one `pack_id` from enabled packs).
3. **Facet Query Generation:** For each uncovered facet (max 5 facets per run to bound latency), generate 1 focused search query (e.g., `"{subject} competitors alternatives comparison"`, `"{subject} user reviews pros cons"`).
4. **Emit SSE Event:** Immediately emit `research_plan_ready` with `{pack_id, subject, facets: [{facet_id, label, search_query, status}]}` so the UI renders the live checklist before fetching begins.
5. **Parallel Facet Acquisition:** Execute uncovered facets concurrently (semaphore limit `3`, max `2–3` URLs per facet via `net/` respecting `egress.py` and `politeness.py`). Tag every stored Bronze blob and Silver document with `facet_id`. Emit `facet_completed` as each finishes.
6. **Structured Comparison Table Extraction:** Once facets complete, extract comparative rows (Subject + Competitors across 3–5 shared columns) into a scoped DuckDB Parquet table `research_compare_<run_id>` so charts and `comparison_matrix` blocks are backed by real SQL queries.

---

## 4. Living Multi-Block Report & Incremental Patching Engine

### 4.1 Report Models (`src/omni_bi/reports/models.py`)

```python
from datetime import datetime
from enum import StrEnum
from typing import Any, Literal
from pydantic import BaseModel, Field


class BlockKind(StrEnum):
    EXECUTIVE_SUMMARY = "executive_summary"
    KPI_STRIP = "kpi_strip"
    COMPARISON_MATRIX = "comparison_matrix"
    CHART = "chart"
    PROS_CONS = "pros_cons"
    NARRATIVE_SECTION = "narrative_section"
    ONTOLOGY_SNAPSHOT = "ontology_snapshot"


class ReportBlock(BaseModel):
    block_id: str                     # Stable slug, e.g. "exec_summary", "competitor_matrix"
    kind: BlockKind
    title: str
    order: int
    payload: dict[str, Any]           # Matches existing ViewSpec or markdown + citations
    source_ids: list[str] = Field(default_factory=list)
    updated_in_version: int = 1


class LivingReport(BaseModel):
    report_id: str
    project_id: str
    title: str
    subject: str
    pack_id: str = "general"
    version: int = 1
    covered_facets: list[str] = Field(default_factory=list)
    blocks: list[ReportBlock] = Field(default_factory=list)
    updated_at: datetime


class ReportPatch(BaseModel):
    op: Literal["append_block", "update_block", "upsert_matrix_row", "remove_block"]
    block_id: str
    kind: BlockKind | None = None
    title: str | None = None
    payload: dict[str, Any] | None = None
    source_ids: list[str] = Field(default_factory=list)
```

### 4.2 Deterministic Patcher (`src/omni_bi/reports/patcher.py`)

Never ask a low-reasoning model to regenerate the entire `LivingReport` JSON on Turn 2+. Instead:
- On **Version 1** (new topic), synthesize an initial multi-block report containing at least: `executive_summary` + `kpi_strip` + `comparison_matrix` (or `chart`) + `pros_cons` + 1–2 `narrative_section` blocks.
- On **Version N+1** (follow-up turns), the LLM emits a small list of `ReportPatch` objects (1–3 patches). `apply_report_patches(report, patches)` applies them deterministically in Python, increments `report.version`, saves a snapshot to `report_versions`, and emits SSE event `report_patched` with `{version, changed_block_ids}`.

---

## 5. Domain Ontology & Entity-Relationship Pipeline

### 5.1 Core Schema (`src/omni_bi/ontology/schema.py`)

```python
from datetime import datetime
from pydantic import BaseModel, Field


class OntologyNode(BaseModel):
    node_id: str                      # Canonical deterministic slug: f"{entity_type.lower()}:{canonical_key}"
    project_id: str
    label: str                        # Display name, e.g. "Metformin", "Supabase"
    entity_type: str                  # From active ResearchPack.entity_types
    aliases: list[str] = Field(default_factory=list)
    summary: str = ""
    source_ids: list[str] = Field(default_factory=list)
    report_block_ids: list[str] = Field(default_factory=list)
    mention_count: int = 1
    updated_at: datetime


class OntologyEdge(BaseModel):
    edge_id: str                      # f"{source_node_id}--{relation}--{target_node_id}"
    project_id: str
    source_node_id: str
    target_node_id: str
    relation: str                     # e.g. "COMPETES_WITH", "HAS_RISK", "MADE_BY"
    evidence_quote: str               # Short verbatim snippet from source
    source_id: str
    confidence: float = 0.85
    created_at: datetime
```

### 5.2 Small-Model-Safe Triple Extractor (`src/omni_bi/ontology/extractor.py`)

- Run extraction **per facet batch** (max 2,500 chars of clean text per call) using strict JSON output mode requesting at most **8 triples** per batch:
  `{"triples": [{"source": "...", "source_type": "...", "relation": "...", "target": "...", "target_type": "...", "quote": "..."}]}`
- Validate every triple against the active `ResearchPack`'s `entity_types` and `relation_types` (drop or coerce unknown types to `"Attribute"` / `"RELATED_TO"`).

### 5.3 Resolver & Subgraph Ranker (`src/omni_bi/ontology/resolver.py`)

- **Canonical Deduplication:** Normalize names (`strip().lower()`, remove punctuation/TM/Inc.) and merge aliases into existing `OntologyNode` rows, incrementing `mention_count` and appending `source_ids`.
- **Cross-Topic Bridging:** When querying `/v1/projects/{id}/ontology?include_cross_project=true`, return edges where a node's `canonical_key` appears in another project so users see how topics connect.
- **Anti-Hairball Cap:** API endpoint `GET /v1/projects/{id}/ontology` accepts `limit=25`, `entity_types=...`, and `focal_node_id=...`. Always return the focal `Subject` node + top `limit-1` connected nodes ranked by `mention_count + degree`.

---

## 6. 3-Tier Persistent Context Manager (`src/omni_bi/harness/context_manager.py`)

Replace raw chat-history stuffing in `harness/prompts.py` with `ContextManager.build_prompt_context(project_id, thread_id, user_query)`:

| Tier | Token Cap | Source | Refresh Rule |
| :--- | :--- | :--- | :--- |
| **Tier 1: Project Intelligence State** | `<= 700` tokens | Active `LivingReport` outline (`block_id: title — 1-line summary`), `covered_facets`, top 15 `OntologyNode` labels + key edges, active DuckDB table names | Loaded fresh on every turn; persists across *all* threads in the project |
| **Tier 2: Rolling Thread Memory** | `<= 500` tokens | `thread_memory.rolling_summary` (compressed older turns) + last **3** verbatim `(user, assistant)` pairs | After every 4th turn, worker/harness compresses turns `1..N-3` into a 120-word factual summary |
| **Tier 3: Turn Evidence** | Dynamic (capped by `max_total_tokens`) | Fresh `doc_search`, `duckdb_sql`, and new facet extractions for the *current* turn | Injected only for the active run |

---

## 7. New REST & SSE Contracts

| Endpoint / Event | Contract | Purpose |
| :--- | :--- | :--- |
| `GET /v1/projects/{id}/report` | Returns latest `LivingReport` with ordered `blocks` | Renders multi-block `ReportCanvas` |
| `GET /v1/projects/{id}/report/versions` | Returns version list + changed block IDs | Version history switcher |
| `POST /v1/projects/{id}/report/export` | Body `{"format": "markdown" \| "html"}` | One-click report export |
| `GET /v1/projects/{id}/ontology` | Query params: `limit=25`, `types`, `include_cross_project` | Feeds radial `OntologyCanvas` |
| `POST /v1/projects/{id}/ontology/{node_id}/expand` | Triggers targeted facet research on selected entity | "Research deeper on this entity" button |
| `GET /v1/extensions` | Lists all `ResearchPack`s, `dlt` connectors, MCP servers, and Actions with enabled/health state | Powers `ExtensionsCatalog` UI |
| `PUT /v1/extensions/packs/{pack_id}` | Toggle `enabled` or save custom `ResearchPack` | User-friendly domain customization |
| `POST /v1/extensions/mcp/test` | Validates MCP server connectivity and lists discovered tools | Zero-config MCP adoption |
| SSE `research_plan_ready` | `{pack_id, subject, facets[]}` | Shows live breadth checklist |
| SSE `facet_completed` | `{facet_id, sources_added, status}` | Updates checklist progress |
| SSE `ontology_updated` | `{nodes_added, edges_added, total_nodes}` | Live badge on `Ontology` tab |
| SSE `report_patched` | `{version, changed_block_ids[]}` | Smoothly updates `ReportCanvas` without reload |

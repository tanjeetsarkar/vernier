# V0_2_SPEC_OVERVIEW_AND_UX.md — Vernier (`omni-bi`) v0.2 Specification

This specification defines **v0.2** on top of the completed `tanjeetsarkar/vernier` (`omni-bi` v0.1.0, Milestones M0–M5). Every schema, table, route, and component below extends Vernier's existing local-first architecture (`Python 3.12+/FastAPI + SQLite WAL/FTS5/sqlite-vec + DuckDB + React 19/Vite/Tailwind 4`) without adding Docker containers, brokers, or multi-tenant infrastructure.

## 1. v0.2 Objectives & Non-Goals

### Objectives
1. **Mobile-First Information Representation:** Add 5 responsive `ViewSpec` types (`kpi_strip`, `card_list`, `ego_explorer`, `anomaly_card`, `comparison_matrix`), fix mobile touch/layout traps in `ChartView`, `TableView`, and `GraphView`, and introduce a single non-stacking `BottomSheet` component.
2. **Zero-Blank-Box Day-1 Magic (`Auto-Digest`):** Automatically profile and digest any ingested CSV/Parquet/URL/RSS source into a 3-bullet summary, 1 headline `ViewSpec`, and 4–5 data-specific clickable starter questions before the user types a prompt.
3. **Progressive Trust UX (`Trust Drawer` & `Freshness Strip`):** Attach deterministic execution provenance (exact DuckDB SQL, row coverage, source freshness, verbatim text spans, and explicit uncertainty flags) to every `ViewSpec` and citation pill.
4. **Lightweight Semantic Layer & `endorsed=true` Compounding:** Store verified metric formulas, business glossary terms, and endorsed queries in SQLite (with optional `data/semantic.yaml` sync), injected in stability order inside `harness/prompts.py` to improve SQL accuracy and LLM prompt-cache hit rates.

### Explicit Non-Goals (Deferred to v0.3+)
- No drag-and-drop dashboard builder or infinite canvas.
- No scheduled cron/push watchlists, DuckDB 2.0 Quack server mode, or DuckDB-WASM static snapshot exports yet (see revisit triggers in `V0_2_IMPLEMENTATION_ROADMAP.md`).
- No breaking changes to existing v0.1 `ViewSpec` kinds (`chart`, `table`, `graph`, `brief`), `mock_script_northeast.json`, or existing `/v1/*` routes.

---

## 2. Feature 1: Mobile-First `ViewSpec`s & Responsive UI

### 2.1 Extended `ViewSpec` Models (`src/omni_bi/models.py`)

Extend `ViewSpec.kind` from `Literal["chart", "table", "graph", "brief"]` to:

```python
ViewKind = Literal[
    "chart",
    "table",
    "graph",
    "brief",
    "kpi_strip",
    "card_list",
    "ego_explorer",
    "anomaly_card",
    "comparison_matrix",
]
```

Add strongly typed payload schemas (validated by each new `Visualizer` plugin before persisting `ViewSpec.spec`):

```python
class KpiItem(BaseModel):
    label: str
    value: str                                     # Pre-formatted display string, e.g. "$1.42M"
    raw_value: float | None = None
    delta_label: str | None = None                 # e.g. "-8.4% vs Q2"
    status: Literal["positive", "negative", "warning", "neutral"] = "neutral"
    sparkline: list[float] = Field(default_factory=list)
    meaning: str | None = None                     # Plain-English 1-line interpretation

class KpiStripSpec(BaseModel):
    items: list[KpiItem] = Field(min_length=1, max_length=6)

class CardListItem(BaseModel):
    id: str
    title: str
    subtitle: str | None = None
    status_label: str | None = None
    status_tone: Literal["positive", "negative", "warning", "neutral"] = "neutral"
    primary_fields: dict[str, str] = Field(default_factory=dict)  # Max 3 shown on card
    detail_fields: dict[str, Any] = Field(default_factory=dict)   # Shown in peek BottomSheet
    source_ids: list[str] = Field(default_factory=list)

class CardListSpec(BaseModel):
    items: list[CardListItem]
    allow_table_toggle: bool = True

class EgoNeighbor(BaseModel):
    entity_id: str
    name: str
    entity_type: str
    relation: str
    direction: Literal["outbound", "inbound"]
    evidence_doc_ids: list[str] = Field(default_factory=list)
    confidence: float = Field(ge=0.0, le=1.0, default=0.8)

class EgoExplorerSpec(BaseModel):
    focal_entity_id: str
    focal_name: str
    focal_type: str
    focal_summary: str | None = None
    neighbors: list[EgoNeighbor] = Field(default_factory=list)

class AnomalyCardSpec(BaseModel):
    headline: str
    explanation: str                               # Plain-language cause/context
    severity: Literal["info", "warning", "critical"] = "warning"
    metric_label: str | None = None
    observed_value: str | None = None
    expected_range: str | None = None
    sparkline: list[float] = Field(default_factory=list)
    suggested_prompt: str | None = None            # 1-tap follow-up chip

class ComparisonMatrixSpec(BaseModel):
    entities: list[str] = Field(min_length=2)      # Column headers (items compared)
    groups: list[dict[str, Any]]                   # [{"group": "Cost", "rows": [{"label": "...", "values": [...], "winner_idx": 0}]}]
```

### 2.2 New Visualizer Plugins (`src/omni_bi/plugins/visualizers/`)

Create 5 small plugins following Vernier's existing `Visualizer` protocol (`registry.py` auto-discovers them):
- `kpi_strip_spec.py` (`name = "kpi_strip"`) — enforces max 6 KPI items.
- `card_list_spec.py` (`name = "card_list"`) — normalizes tabular/entity lists for mobile cards.
- `ego_explorer_spec.py` (`name = "ego_explorer"`) — builds focal entity + grouped neighbor payload from SQLite `entities`/`edges` or explicit input.
- `anomaly_card_spec.py` (`name = "anomaly_card"`) — emits semantic alert card with optional 1-tap follow-up prompt.
- `comparison_matrix_spec.py` (`name = "comparison_matrix"`) — validates symmetric row lengths across compared entities.

Update `src/omni_bi/plugins/tools/create_view.py` so the LLM can invoke all 9 `ViewKind` values cleanly.

### 2.3 Frontend Responsive & Mobile Rules (`web/src/`)

Use Tailwind 4 **container queries** (`@container`) on every `ViewCanvas` card so components adapt to their container width (360px–430px phones *and* narrow desktop split panes).

| Component (`web/src/components/`) | Required v0.2 Mobile & Desktop Behavior |
| :--- | :--- |
| **`BottomSheet.tsx` (New)** | Single non-stacking sheet anchored to the bottom on `< 768px` (and right-side drawer on `>= 768px`). Must trap focus cleanly, support browser Back via `history.pushState` / `popstate`, and render an explicit `X` close button. Opening a new sheet replaces the active one (never stacks). |
| **`views/ChartView.tsx` (Upgrade)** | Attach `ResizeObserver` to wrapper `<div>` calling `chart.resize()`. Set explicit container height (`180px` compact, `300px` featured). Set `tooltip.confine = true` and `triggerOn = 'mousemove|click'`. Below `640px`, disable floating HTML tooltip popovers (avoiding `echarts#16454`) and instead bind ECharts `axisPointer` / `updateAxisPointer` to a **fixed readout bar above the chart** for smooth finger-drag scrubbing. Collapse >6 legend items into a horizontal scrollable chip strip. |
| **`views/TableView.tsx` (Upgrade)** | Below `640px`, default to stacked **Card List mode** (2–3 primary columns + status pill; tap opens `BottomSheet` with all columns). Provide an explicit toggle to **Scrollable Table mode** using `@tanstack/react-table` `columnPinning` (`left: [firstCol]`) with CSS `position: sticky`, opaque background, and inset right shadow on `getIsLastColumn('left')`. Cap default visible mobile columns at 4 with a column-picker toggle. |
| **`views/GraphView.tsx` (Upgrade)** | Below `768px`, automatically render **`EgoExplorerView.tsx`** (focal entity card + neighbor groups by relation + tap-to-recenter + breadcrumb trail) instead of a cramped React Flow canvas, with an optional *"Open full canvas"* button. On desktop (`>= 768px`), keep React Flow with a toggle to Ego view. |
| **`views/KpiStripView.tsx` (New)** | 1–2 column grid on mobile, 3–4 columns on desktop; big value + delta pill above monochrome ECharts sparkline; color reserved strictly for `status` tone. |
| **`views/CardListView.tsx` (New)** | Renders `card_list` items; tap opens peek `BottomSheet` with `detail_fields` and clickable source citations. |
| **`views/AnomalyCardView.tsx` (New)** | Semantic-bordered alert card with inline mini-sparkline and clickable `suggested_prompt` chip that prefills/submits a follow-up run. |
| **`views/ComparisonMatrixView.tsx` (New)** | Desktop: full matrix with sticky left label column. Mobile (`< 640px`): sticky top 2-entity selector dropdowns + accordion-grouped attribute rows (eliminates horizontal multi-column scrolling). |
| **`App.tsx` (Mobile Navigation)** | Below `768px`, replace side-by-side desktop panes with a clean 4-tab bottom navigation bar: **Sources**, **Research**, **Canvas**, **Decisions** (with badge counts for pending approvals and new views). |

---

## 3. Feature 2: Instant Day-1 Auto-Digest + Starter Chips

Eliminate blank-box paralysis by delivering immediate analytical value the moment any CSV, Parquet, JSON, URL, or RSS feed is ingested—before the user types a single prompt.

### 3.1 `SourceDigest` Model & SQLite Table

Add to `src/omni_bi/models.py`:

```python
class StarterQuestion(BaseModel):
    label: str                                     # Short chip text (<= 65 chars)
    prompt: str                                    # Full analytical prompt sent on click
    intent_hint: Literal["analytics", "research", "hybrid", "decision"] = "hybrid"

class SourceDigest(BaseModel):
    id: str                                        # "dig_<uuid>"
    source_id: str                                 # "ds_*" or "doc_*"
    source_kind: Literal["dataset", "document"]
    headline: str
    bullets: list[str] = Field(min_length=1, max_length=4)
    headline_view: ViewSpec | None = None          # Auto-generated kpi_strip or anomaly_card
    starter_questions: list[StarterQuestion] = Field(min_length=3, max_length=5)
    generated_by: Literal["deterministic", "llm"] = "deterministic"
    created_at: datetime
```

Add SQLite table in `src/omni_bi/store/sqlite_knowledge.py`:

```sql
CREATE TABLE IF NOT EXISTS source_digests (
    id TEXT PRIMARY KEY,
    source_id TEXT NOT NULL UNIQUE,
    source_kind TEXT NOT NULL,
    digest_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
```

### 3.2 Generation Pipeline (`src/omni_bi/services.py`)

Keep Day-1 ingestion fast (`< 2s` for deterministic path, zero blocking if LLM is offline):
1. **For Datasets (`ds_*`):** Immediately after DuckDB registration and profiling:
   - Run deterministic statistical checks: row count, date column span (`MIN`/`MAX`), top numeric column totals/averages, high-null columns (`> 10%`), and top categorical breakdown.
   - Build a `kpi_strip` `ViewSpec` (row count, key numeric metric, date span, data completeness `%`) and 4 deterministic **data-specific** starter questions using actual column names (e.g., *"Show monthly trend of `revenue` by `region`"* or *"Check outliers and missing values in `margin`"*).
   - If `OMNI_AUTO_DIGEST_LLM=true` and an LLM provider is reachable, optionally enrich the 3 bullets and starter questions (with a strict 8-second timeout falling back silently to the deterministic digest).
2. **For Documents (`doc_*`):** Extract title, word count, publish date, top sentences/headings, and generate 3–4 starter questions (including a hybrid prompt if any DuckDB dataset already exists: *"Compare this article against dataset `<latest_dataset>`"*).
3. **API Contract:**
   - `POST /v1/ingest` returns `digests: list[SourceDigest]` alongside ingested `documents`/`datasets`.
   - `GET /v1/sources/{source_id}/digest` fetches a stored digest.
   - `GET /v1/workspace/starter-state` returns recent digests + top cross-source starter chips for the empty thread home screen.
4. **Frontend (`EmptyThreadHome.tsx`):** When a thread has zero runs, display the latest `SourceDigest` card(s) and clickable `StarterQuestion` chips directly inside `ThreadChat.tsx` (never a blank empty prompt box).

---

## 4. Feature 3: Progressive Trust Drawer & Data Freshness Strip

Every number and claim in Vernier must be verifiable in one tap without cluttering the default view.

### 4.1 Provenance & Uncertainty Schema (`src/omni_bi/models.py`)

Add optional `provenance` to `ViewSpec` and `Run`:

```python
class CitedPassage(BaseModel):
    citation_index: int                            # 1-based [1], [2]
    source_id: str                                 # "doc_*" or "ds_*"
    source_title: str
    source_uri: str
    ingested_at: datetime
    excerpt: str                                   # Exact verbatim passage or SQL result snippet

class ExecutionProvenance(BaseModel):
    sql_queries: list[str] = Field(default_factory=list)
    rows_analyzed: int | None = None
    total_rows: int | None = None
    sampled: bool = False
    filters_applied: list[str] = Field(default_factory=list)
    passages: list[CitedPassage] = Field(default_factory=list)
    uncertainty_flags: list[Literal[
        "partial_coverage",
        "source_blocked",
        "stale_source",
        "low_confidence",
        "unverified_claim",
    ]] = Field(default_factory=list)
    data_freshness: dict[str, datetime] = Field(default_factory=dict)  # source_id -> ingested_at
```

- Persist `provenance_json TEXT NOT NULL DEFAULT '{}'` on `view_specs` (backward-compatible `ALTER TABLE` migration in `sqlite_base.py`).
- Capture `ExecutionProvenance` automatically inside `harness/dispatch.py` from `duckdb_sql` and `doc_search`/`web_fetch` tool results, attaching it to subsequent `create_view` and `run_completed` payloads—never relying on the LLM to self-report SQL or URLs.

### 4.2 Frontend Trust Components
- **`FreshnessStrip.tsx` (New):** Compact 1-line strip at the top of every `ViewCanvas` card and `RunCard` showing source badges, row count/sampling notice (e.g., *"14,200 rows · Updated 12m ago"*), and amber/red pills for any `uncertainty_flags`.
- **`TrustDrawer.tsx` (New):** Triggered by a subtle **"How was this calculated?"** button on every `ViewSpec` and `RunCard`. Opens inline collapsible drawer (desktop) or `BottomSheet` (mobile) displaying:
  1. Exact read-only DuckDB SQL queries executed (with copy button).
  2. Row counts, sampling status, and applied filters.
  3. Verbatim retrieved passages with clickable source links and timestamps.
- **`CitedMarkdown.tsx` (Upgrade):**
  - Render a compact **source badge strip** above long answers showing all cited sources upfront.
  - Clicking/tapping any `[N]` citation pill opens the exact `CitedPassage` in a desktop popover or mobile `BottomSheet` (never a broken footnote jump).

---

## 5. Feature 4: Lightweight Semantic Layer & `endorsed=true` Compounding

Prevent valid-syntax-but-wrong SQL and repeated prompt re-explaining by storing canonical business definitions and verified queries.

### 5.1 Data Model & SQLite Table

Add to `src/omni_bi/models.py`:

```python
class SemanticEntry(BaseModel):
    id: str                                        # "sem_<uuid>"
    kind: Literal["metric", "glossary", "endorsed_query"]
    name: str                                      # e.g. "net_revenue", "active_customer"
    description: str                               # Plain-English business meaning
    dataset_name: str | None = None                # Optional DuckDB table scope
    sql_expression: str | None = None              # Canonical SQL formula or full verified SELECT
    synonyms: list[str] = Field(default_factory=list)
    endorsed: bool = True
    source_run_id: str | None = None               # Populated when endorsed from a Run
    created_at: datetime
    updated_at: datetime
```

Add SQLite table in `src/omni_bi/store/sqlite_knowledge.py`:

```sql
CREATE TABLE IF NOT EXISTS semantic_entries (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    name TEXT NOT NULL UNIQUE,
    description TEXT NOT NULL,
    dataset_name TEXT,
    sql_expression TEXT,
    synonyms_json TEXT NOT NULL DEFAULT '[]',
    endorsed INTEGER NOT NULL DEFAULT 1,
    source_run_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
```

Optional YAML sync (`src/omni_bi/cli.py`): `omni-bi semantic import <file.yaml>` and `omni-bi semantic export <file.yaml>` so power users can version-control definitions in Git while general users manage them in the UI.

### 5.2 Stability-Ordered Prompt Injection (`src/omni_bi/harness/prompts.py`)

To maximize OpenAI/Anthropic/Ollama prompt-cache hit rates and keep token usage bounded, construct the system prompt in strict **stability order**:
1. **Static System Instructions** (least volatile)
2. **Endorsed Semantic Layer Block** (compact `<= 4 KB` summary of `endorsed=True` metrics, glossary terms, and relevant endorsed queries, sorted deterministically by `name`)
3. **Active Dataset Schema Profiles** (sorted deterministically by `dataset.name`)
4. **Thread History**
5. **Current User Prompt** (most volatile)

### 5.3 API Routes & Tool
- **`src/omni_bi/api/routes/semantic.py` (New):**
  - `GET /v1/semantic` (filter by `kind`, `dataset_name`, `endorsed`)
  - `POST /v1/semantic` (create metric/glossary/endorsed_query)
  - `PATCH /v1/semantic/{id}` (edit or toggle `endorsed`)
  - `DELETE /v1/semantic/{id}`
  - `POST /v1/runs/{run_id}/endorse` — 1-click endorsement promoting a verified run's SQL + summary into an `endorsed_query` semantic entry.
- **`src/omni_bi/plugins/tools/lookup_semantic.py` (New `Tool`):** Allows the LLM to search full semantic definitions by keyword/synonym when the workspace exceeds the 4 KB prompt budget.
- **UI (`RunCard.tsx` + `SourcesPanel.tsx`):** Add a **"✓ Endorse"** button on completed runs (promoting verified SQL into the Semantic Layer) and a **"Metrics & Glossary"** tab inside `SourcesPanel.tsx`.

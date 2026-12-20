# V0_3_SPEC_INVESTIGATION_AND_ACQUISITION.md — Vernier (`omni-bi`) v0.3 Part 2

This specification defines the **Graphical Investigation Workbench**, **5th Plugin Protocol (`Transform`)**, **Entity Resolution & Contradiction Tracking**, and the **4-Tier Compliant Acquisition Pipeline** for `tanjeetsarkar/vernier` (`omni-bi` v0.3).

## 1. Investigative Ontology & SQLite Schema

Following [OCCRP FollowTheMoney (FtM)](https://followthemoney.tech/docs/statements/) and [STIX 2.1](https://docs.oasis-open.org/cti/stix/v2.1/os/stix-v2.1-os.html), decouple **canonical entities & atomic statements** from **per-project visual canvas layout**.

### 1.1 Canonical Models (`src/omni_bi/models.py`)

```python
EntitySchema = Literal[
    "Person", "Organization", "Facility", "Asset",
    "Domain", "Media", "Event", "Document", "Claim"
]
SourceReliability = Literal["A", "B", "C", "D", "E", "F"]  # Admiralty scale
OpinionState = Literal["unreviewed", "corroborated", "contested", "disputed", "retracted"]

class Statement(BaseModel):
    id: str                                        # "stmt_<uuid>"
    entity_id: str                                 # Canonical entity ID
    prop: str                                      # e.g. "address", "director", "accreditation_status"
    value: str
    original_value: str | None = None
    source_dataset: str                            # Plugin or source name
    snapshot_sha256: str | None = None             # Immutable blob hash in data/blobs/
    confidence: int = Field(ge=0, le=100, default=75)
    source_reliability: SourceReliability = "C"
    opinion_state: OpinionState = "unreviewed"
    first_seen: datetime
    last_seen: datetime
    external: bool = False                         # True until resolved/accepted

class EntityLink(BaseModel):
    id: str                                        # "lnk_<uuid>"
    source_entity_id: str
    target_entity_id: str
    relation: str                                  # e.g. "DIRECTOR_OF", "OWNS", "LOCATED_AT", "CITED_IN"
    epistemic_status: Literal["verified", "inferred", "co_occurrence", "contradiction"] = "inferred"
    start_date: str | None = None
    end_date: str | None = None
    role_metadata: dict[str, Any] = Field(default_factory=dict)
    statement_ids: list[str] = Field(default_factory=list)
    confidence: int = Field(ge=0, le=100, default=75)

class ResolutionJudgement(BaseModel):
    entity_a: str
    entity_b: str
    decision: Literal["POSITIVE", "NEGATIVE", "UNSURE"]
    reason: str = ""
    decided_at: datetime

class CanvasNode(BaseModel):
    project_id: str
    entity_id: str
    node_kind: EntitySchema
    x: float = 0.0
    y: float = 0.0
    pinned: bool = False                           # Preserved across auto-layout runs
    collapsed: bool = False
    group_id: str | None = None                    # Parent sub-flow / combo ID
    ui_state: Literal["normal", "paywall", "blocked", "loading"] = "normal"
    ui_meta: dict[str, Any] = Field(default_factory=dict)  # Thumbnail URI, blocked reason, etc.
```

### 1.2 SQLite Schema (`src/omni_bi/store/sqlite_investigation.py`)

```sql
CREATE TABLE IF NOT EXISTS canonical_entities (
    id TEXT PRIMARY KEY,
    schema_type TEXT NOT NULL,                     -- Person, Organization, Facility, Media, etc.
    primary_name TEXT NOT NULL,
    identifiers_json TEXT NOT NULL DEFAULT '{}',   -- {"cin": "...", "npi": "...", "domain": "..."}
    thumbnail_blob_hash TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS statements (
    id TEXT PRIMARY KEY,
    entity_id TEXT NOT NULL REFERENCES canonical_entities(id),
    prop TEXT NOT NULL,
    value TEXT NOT NULL,
    original_value TEXT,
    source_dataset TEXT NOT NULL,
    snapshot_sha256 TEXT,
    confidence INTEGER NOT NULL DEFAULT 75,
    source_reliability TEXT NOT NULL DEFAULT 'C',
    opinion_state TEXT NOT NULL DEFAULT 'unreviewed',
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    external INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_statements_entity_prop ON statements(entity_id, prop);

CREATE TABLE IF NOT EXISTS entity_links (
    id TEXT PRIMARY KEY,
    source_entity_id TEXT NOT NULL REFERENCES canonical_entities(id),
    target_entity_id TEXT NOT NULL REFERENCES canonical_entities(id),
    relation TEXT NOT NULL,
    epistemic_status TEXT NOT NULL DEFAULT 'inferred',
    start_date TEXT,
    end_date TEXT,
    role_metadata_json TEXT NOT NULL DEFAULT '{}',
    statement_ids_json TEXT NOT NULL DEFAULT '[]',
    confidence INTEGER NOT NULL DEFAULT 75
);

CREATE TABLE IF NOT EXISTS resolution_judgements (
    entity_a TEXT NOT NULL,
    entity_b TEXT NOT NULL,
    decision TEXT NOT NULL,                        -- POSITIVE | NEGATIVE | UNSURE
    reason TEXT NOT NULL DEFAULT '',
    decided_at TEXT NOT NULL,
    PRIMARY KEY (entity_a, entity_b)
);

CREATE TABLE IF NOT EXISTS canvas_nodes (
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    entity_id TEXT NOT NULL REFERENCES canonical_entities(id),
    node_kind TEXT NOT NULL,
    x REAL NOT NULL DEFAULT 0.0,
    y REAL NOT NULL DEFAULT 0.0,
    pinned INTEGER NOT NULL DEFAULT 0,
    collapsed INTEGER NOT NULL DEFAULT 0,
    group_id TEXT,
    ui_state TEXT NOT NULL DEFAULT 'normal',
    ui_meta_json TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (project_id, entity_id)
);

CREATE TABLE IF NOT EXISTS transform_jobs (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    plugin_name TEXT NOT NULL,
    params_hash TEXT NOT NULL,
    status TEXT NOT NULL,                          -- queued | running | completed | failed
    result_count INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    started_at TEXT NOT NULL,
    finished_at TEXT
);

CREATE TABLE IF NOT EXISTS transform_cache (
    cache_key TEXT PRIMARY KEY,                    -- SHA-256(plugin + version + norm_key + params)
    payload_json TEXT NOT NULL,
    expires_at TEXT NOT NULL
);
```

---

## 2. 5th Plugin Protocol: `Transform` & Entity Resolution

### 2.1 `Transform` Protocol (`src/omni_bi/plugins/protocols.py`)

```python
class TransformResult(BaseModel):
    entities: list[dict[str, Any]] = Field(default_factory=list)
    statements: list[Statement] = Field(default_factory=list)
    links: list[EntityLink] = Field(default_factory=list)
    raw_snapshots: list[dict[str, Any]] = Field(default_factory=list)  # {sha256, url, status, mime}
    ui_messages: list[dict[str, str]] = Field(default_factory=list)    # {level, text}

class Transform(Protocol):
    name: str                                      # e.g. "sec_edgar_company", "local_exiftool"
    description: str
    input_schemas: list[EntitySchema]              # Which node types can invoke this transform
    cache_ttl_seconds: int                         # e.g. 86400 for filings, 3600 for live news
    InputSchema: type[BaseModel]
    async def run(self, ctx: PluginContext, entity: dict[str, Any], params: BaseModel) -> TransformResult: ...
```

**Design rule:** Transforms run asynchronously via `POST /v1/projects/{id}/transforms/run` (returning `job_id` immediately and streaming `transform_completed` SSE events). They **never** overwrite canonical entities directly; results pass through `EntityResolver` first.

### 2.2 3-Tier Entity Resolution (`src/omni_bi/investigation/resolver.py`)

1. **Deterministic Auto-Merge:** Exact match on normalized jurisdiction-scoped identifiers (`cin`, `din`, `ein`, `cik`, `npi` with 10-digit check-digit validation, `uk_company_number`, `lei`, `domain`).
2. **DuckDB Blocking + Fuzzy Scoring:** Normalize names (lowercase, strip legal suffixes `Ltd`/`Pvt Ltd`/`LLC`/`Inc`, Unicode fold), block via DuckDB token/country keys, and compute TF-IDF token similarity (downweighting common tokens like `"hospital"`, `"group"`, `"services"`).
3. **Reversible HITL Judgements & Person Disambiguation Guardrail:**
   - Check `resolution_judgements`: if `NEGATIVE` exists (directly or transitively), never merge.
   - For `schema_type == "Person"`, **never auto-merge on name alone**—require at least one matching secondary identifier (`din`, `npi`, `orcid`, `domain`, or corroborated `organization` + `city`). Otherwise emit as a separate candidate entity with a merge suggestion in the UI.
   - Contradiction detector: Whenever two active `statements` on the same `(entity_id, prop)` carry materially different normalized values (e.g., different `address` or `status`), flag `opinion_state="contested"` and emit a red contradiction badge on the canvas.

### 2.3 Starter Transform Plugins (`src/omni_bi/plugins/transforms/`)

| Plugin File | `input_schemas` | Legitimate Public Source | Rate Limit & Guardrail |
| :--- | :--- | :--- | :--- |
| `sec_edgar.py` | `["Organization"]` | `data.sec.gov` submissions & XBRL JSON | `<= 10 req/s`, mandatory `OMNI_CONTACT_USER_AGENT` |
| `rdap_ct.py` | `["Domain", "Organization"]` | RFC 9082/9083 RDAP bootstrap + `crt.sh` JSON | 10 s timeout + fallback cache on `crt.sh` |
| `healthcare_npi_cms.py` | `["Facility", "Person"]` | US NPPES NPI Registry v2.1 + CMS Provider Data API | Free keyless, daily updates, max 200/req |
| `wikidata_academic.py` | `["Person", "Organization", "Facility"]` | Wikidata REST/SPARQL + OpenAlex (API key) + PubMed E-utilities | Respect `User-Agent`, BYOK keys for OpenAlex/PubMed |
| `local_exiftool.py` | `["Media", "Document"]` | Local `exiftool -a -G1 -s -json` (read-only copy) | 100% offline, zero external network leakage |
| `web_pivot.py` | `["Organization", "Facility", "Person", "Domain"]` | Vernier's 4-tier acquisition + SearXNG public search | Minimized query, SSRF-blocked, telemetry-tracked |

*(Optional BYOK corporate/legal adapters for UK Companies House, India MCA, CourtListener v4, and OpenSanctions/Yente plug into the exact same `Transform` protocol via `.env` API keys.)*

---

## 3. Graphical Investigation Canvas & Automatic Layout (`web/`)

Extend `web/src/components/views/GraphView.tsx` into **`InvestigationBoard.tsx`** backed by `@xyflow/react` + **`elkjs`** (run inside a dedicated Web Worker `web/src/lib/elkWorker.ts` so the main UI thread never freezes).

### 3.1 4 Automatic Layout Modes + Pin-on-Drag
1. **Layered (`org.eclipse.elk.layered`):** Default for corporate ownership, subsidiaries, and causal claim chains (`DOWN` or `RIGHT`, orthogonal edge routing).
2. **Radial (`org.eclipse.elk.radial`):** Default when opening a focal Person, Hospital, or Company (concentric 1–2 hop rings).
3. **Grouped / Compound (`@xyflow/react` Sub Flows + `elk.layered` + `elk.disco`):** Groups evidence cards inside collapsible `parentId` frames by Source, Hypothesis, or Jurisdiction, with `disco` packing disconnected orphans cleanly.
4. **Stress (`org.eclipse.elk.stress`) + Synced Time Bar:** Open-ended network discovery paired with a synchronized `echarts` Time Bar filtering visible nodes/links by `start_date`/`end_date` or `first_seen`.
- **Pin-on-Drag:** Dragging any card sets `pinned = true` in SQLite (`PATCH /v1/projects/{id}/canvas/nodes/{entity_id}`); subsequent auto-layout runs preserve pinned coordinates.

### 3.2 Anti-Hairball & Visual Encoding Grammar
- **1-Hop Default + Selective Expand (`> 15` neighbors):** Hubs with `> 15` unexpanded neighbors display a `+N` badge; clicking opens a **Selective Expand** modal/`BottomSheet` to filter by `schema_type`, relation type, or top-K degree before adding cards.
- **Collapsed Combos:** Homogeneous leaf clusters (e.g., `> 6` documents or photos attached to one entity) auto-collapse into a single combo node with a count pill and merged **combo edge**; double-click toggles expansion.
- **3-Tier Semantic Zoom (`useViewportStore` boolean tier selectors):**
  - `zoom < 0.45`: Compact colored pill + icon + title only; hide thumbnails and edge labels.
  - `0.45–0.85`: Type badge + photo/doc thumbnail crop + 1-line subtitle; edge labels on hover/select.
  - `zoom > 0.85`: Full evidence card (photo preview, website favicon + snippet, PDF excerpt, confidence pill, contradiction indicator).
- **Thread (Edge) Styles:** `verified` = solid line; `inferred` = dashed line; `co_occurrence` = dotted line; `contradiction` = solid red accent with conflict badge; stroke width scaled logarithmically by supporting `statement_ids.length`. Selecting a node dims unrelated background threads.
- **Blocked / Paywall Node Card:** Nodes in `ui_state = "paywall" | "blocked"` render an amber lock badge with the detection reason (e.g., `schema.org isAccessibleForFree: false` or `cf-mitigated: challenge`), free metadata, 1-click **Primary-Source Pivot** buttons, and a **Drop PDF / Paste HTML / Drop Screenshot** manual-clip zone directly on the card.
- **Mobile (`390px`) Degradation:** Below `768px`, default to `EgoExplorerView` + `BottomSheet` (including Selective Expand and right-click Transform actions as tap menus), with an opt-in peek canvas using `nodeDragThreshold={8}` to prevent accidental drags during panning.

---

## 4. 4-Tier Compliant Information Acquisition (`src/omni_bi/net/acquisition.py`)

Replace ad-hoc fetching with a single unified `AcquisitionPipeline` used by both `Ingestor` and `Transform` plugins:

1. **Tier 1 — API & Feed First:** Route known registry/academic domains directly to registered API transforms; use `feedparser` with `etag`/`modified` (`304 Not Modified`) for RSS/Atom.
2. **Tier 2 — Polite, Resilient HTTP (`httpx` + `protego` + `hishel` + `extruct` + `trafilatura`):**
   - Check `/robots.txt` per origin using **`protego`** (20/20 RFC 9309 compliance + `Crawl-delay` support; treat `5xx` on `robots.txt` as temporary disallow).
   - Wrap `httpx.AsyncClient` with **`hishel`** SQLite HTTP caching (`ETag` / `If-Modified-Since` conditional revalidation).
   - Enforce per-domain async token-bucket rate limiter; parse `Retry-After` (integer seconds or HTTP-date) on `429`/`503`; never retry `401`/`402`/`403`/`404`.
   - Extract structured metadata first with **`extruct`** (JSON-LD, OpenGraph, Microdata), then main content via `trafilatura.bare_extraction(..., with_metadata=True)`.
3. **Tier 3 — Playwright SPA Fallback (Opt-In `OMNI_PLAYWRIGHT_FALLBACK=true`):**
   - Trigger **only** when Tier 2 returns HTTP `200`, is not a paywall/challenge, and extracted text is `< 200` chars with SPA script markers.
   - Use `page.route()` to `route.abort()` `image`, `media`, `font`, and tracker domains; hard 15 s timeout; immediate circuit-break on `403`/`429`.
4. **Tier 4 — BYOK Reader/Search Adapters:** Pluggable providers via `.env` (`SearXNG`, `Jina Reader`, `Firecrawl`, `Tavily`, `Exa`) respecting per-provider telemetry in `source_telemetry`.

### Paywall/Block Classifier & Constructive Fallbacks
Before content extraction, classify every response:
- `HTTP 401/402/403` → `blocked` / `auth_required`
- Header `cf-mitigated == "challenge"` → `blocked_challenge`
- Redirect path matching `/login`, `/signin`, `/subscribe`, `/paywall` → `paywall`
- `extruct` JSON-LD/Microdata `isAccessibleForFree` normalized to `false` (boolean or string `"false"`) → `paywall`

When classified as `paywall` or `blocked`:
1. Never ingest error/challenge HTML as document body. Save raw snapshot hash + free metadata (`title`, `author`, `published_at`, `url`).
2. Emit an explicit `ui_state="paywall"|"blocked"` node with **Primary-Source Pivot** suggestions (SEC EDGAR, CourtListener, OpenAlex/Unpaywall DOI lookup, Wayback CDX `filter=statuscode:200`).
3. Expose `POST /v1/projects/{id}/nodes/{entity_id}/manual-clip` accepting pasted HTML, PDF upload, or screenshot image—running local `extruct`/`trafilatura`/PDF-text/ExifTool and stamping `acquisition_method="manual_clip"` with full SHA-256 provenance.

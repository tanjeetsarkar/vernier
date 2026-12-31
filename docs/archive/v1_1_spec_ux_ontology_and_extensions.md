# Vernier v1.1 — Living Report UX, Ontology Graph & Extensions Catalog Specification

**Status:** Normative Frontend & UX Specification (builds on v1.0 `WorkspaceSplit.tsx`, `WorkspaceBar.tsx`, and Tailwind v4 tokens)  
**Design Principle:** Keep the calm 3-destination navigation (`Workspace`, `Data`, `Actions`) intact while turning the main stage into a **Living Intelligence Report + Clean Ontology Explorer**, and surfacing extensibility through an approachable **Extensions Catalog**.

---

## 1. Layout Continuity & Stage Upgrade (`WorkspaceSplit.tsx`)

Do **NOT** add extra top-level tabs to `WorkspaceBar.tsx`. Keep strictly:
- Left: `VernierLogo` + Project Switcher
- Center: `Workspace` | `Data` | `Actions`
- Right: Subtle **Extensions** icon button (plug icon + tooltip `"Extensions & Packs"`) + Theme toggle + User menu

### Inside `WorkspaceSplit.tsx`
- **Left Pane (`AnalysisRail`, 360px–380px, collapsible):**
  - Displays the user's conversation, a compact **Live Research Plan Checklist** (during runs: `✓ Overview · ✓ Competitors · ⟳ Reviews · ○ Pros & Cons` with a `+ Add angle` link), concise 2–3 sentence turn replies, and any **Just-in-Time Extension Suggestion** pill (e.g., *"Enable Medicine & Healthcare pack for clinical/NPI data?"*).
  - Docked follow-up input at the bottom always reminds the user subtly: *"Ask a follow-up to update this report & ontology…"*
- **Main Stage (`InsightStage`, flex-1):**
  - **Stage Header:** Clean segmented toggle with 3 views:
    1. **`Report`** (Default — renders `ReportCanvas.tsx`, replacing isolated single-chart view)
    2. **`Ontology`** (Renders `OntologyCanvas.tsx` with a live entity count badge, e.g., `Ontology · 18`)
    3. **`Data`** (Renders `@tanstack/react-table` for the Silver Parquet / web-extracted tables backing the report)
  - Right side of Stage Header: Version pill (`v3` dropdown) + `Export` button (`Markdown` / `HTML`).

---

## 2. `ReportCanvas.tsx` — Multi-Block Living Report Layout

The `Report` view MUST read like a crisp, editorial intelligence dossier—not a chat feed.

### Block Rendering Rules

| `BlockKind` | Visual Component & Layout | Width |
| :--- | :--- | :--- |
| `executive_summary` | Editorial lead card on `bg-surface` with `border-border`, `CitedMarkdown` inline `[1]` pills | Full width (`col-span-12`) |
| `kpi_strip` | Existing `KpiStripView.tsx` (3–4 high-signal stat tiles with `font-mono` figures) | Full width (`col-span-12`) |
| `comparison_matrix` | Existing `ComparisonMatrixView.tsx` comparing focal subject vs. competitors/alternatives | Full width (`col-span-12`) |
| `chart` | Existing `ChartView.tsx` with `VERNIER_ECHARTS_BASE` theme (multiple charts flow in a 2-col grid on desktop) | Half or Full (`col-span-12 lg:col-span-6`) |
| `pros_cons` | New `ProsConsCard.tsx`: 2-column balanced card (left `border-l-2 border-ok` Strengths, right `border-l-2 border-danger` Risks/Cons, each bullet cited) | Full width (`col-span-12`) |
| `narrative_section` | Clean heading + 1–2 concise paragraphs (`CitedMarkdown`) covering a specific research facet | Full width (`col-span-12`) |
| `ontology_snapshot` | Compact 220px preview showing top 6 connected entities with `"Open full Ontology ->"` button | Half or Full (`col-span-12 lg:col-span-6`) |

### Incremental Update Feedback
- When SSE event `report_patched` arrives with `changed_block_ids`, smoothly scroll or highlight updated blocks with a subtle `bg-accent-soft text-accent` badge reading **`Updated in v{N}`** for 10 seconds (or until dismissed).
- Every block card displays a quiet footer: `Sources: N · Verify` (clicking opens `TrustDrawer` scoped to that block's `source_ids`) + `Ask about this` (prefills the follow-up input with context for that block).

---

## 3. `OntologyCanvas.tsx` — Readable Entity-Relationship Graph

Replace the cluttered raw-evidence layout in `InvestigationBoard.tsx` with a **Focal Radial / Concentric Ontology Graph** built on `@xyflow/react` + `elkjs` (radial/layered algorithm).

### Anti-Hairball Layout Rules
1. **Hard Cap of 25 Visible Nodes by Default:** Render the focal `Subject` at the center (`Ring 0`), direct high-centrality relations (`Competitor`, `Organization`, `Feature`/`Ingredient`) on `Ring 1`, and supporting attributes (`Strength`, `Risk`, `Metric`, `Person`) on `Ring 2`. Show a subtle pill if more exist: `Showing top 25 of 64 entities`.
2. **Type-Coded Node Cards (`OntologyNodeCard.tsx`):** Compact rounded cards (`max-w-[180px]`, 2 lines max: Type badge + Label + mention count dot). Never render long paragraphs inside graph nodes.

| Entity Type | Accent Token | Visual Role |
| :--- | :--- | :--- |
| `Subject` | `bg-brand text-white` | Center focal anchor (larger scale) |
| `Competitor` / `Organization` | `border-accent bg-accent-soft text-ink` | Market / alternative ring |
| `Strength` | `border-ok bg-ok-soft text-ink` | Positive attributes / pros |
| `Risk` | `border-danger bg-danger-soft text-ink` | Cons, side effects, warnings |
| `Attribute` / `Feature` / `Ingredient` | `border-border-strong bg-surface text-ink` | Structural properties |
| `Metric` / `Person` | `border-brand bg-brand-soft text-ink` | Quantitative benchmarks / key people |

3. **Labeled Directed Edges:** Every edge displays a clean pill label (`COMPETES_WITH`, `HAS_RISK`, `MADE_BY`) in `10px font-mono text-ink-muted` on a `bg-canvas` chip so edges are readable at a glance.
4. **Top Filter Bar (Floating Pill Strip):**
   - Filter chips: `All` | `Competitors` | `Pros & Cons` | `Ecosystem` | `Cross-Topic` (toggle to show nodes shared with other Vernier projects).
5. **Interactive Node Inspector (`NodeDetails.tsx` Slide-Over):**
   - Clicking any node opens a right slide-over displaying:
     - Entity summary & aliases
     - Connected relationships grouped by direction (*Outgoing* / *Incoming*)
     - Exact `evidence_quote` snippets with clickable source links
     - Primary CTA button: **`Research deeper on "{label}"`** (calls `POST /v1/projects/{id}/ontology/{node_id}/expand`, expanding both the ontology and patching the Living Report).

---

## 4. `ExtensionsCatalog.tsx` — Visible, User-Friendly Extensibility

Accessible via the **Extensions** plug icon in `WorkspaceBar.tsx` (opens as a clean full-height slide-over or view without cluttering main navigation).

### 4 Plain-English Sections (Zero Developer Jargon)

1. **Research Packs (Domain Blueprints)**
   - Cards for `General Intelligence`, `Medicine & Healthcare`, `Software & SaaS`, `Companies & Markets`.
   - Each card shows: Name, 1-sentence description, pills of its default research angles, toggle switch (`Enabled`), and a **`+ Create Custom Pack`** button (simple 4-field form: Name, Trigger keywords, Research angles list, Entity types list).
2. **Data Connectors**
   - Cards for `Local Files (CSV/Parquet/JSON)`, `Web & RSS Monitors`, `dlt Connectors (Postgres, REST, GitHub, Stripe)`, and `Docling PDF/Office Parser`.
   - Shows live status dot (`Ready` / `Not configured` / `Optional profile`) and `Configure` button.
3. **External Tools (MCP Servers)**
   - Clean list of connected MCP servers (`mcp_adapter.py`) + **`+ Connect MCP Server`** form (Name + URL/command + **`Test & Discover Tools`** button that lists discovered tools in plain English).
4. **Actions & Alerts**
   - Cards for `n8n / Windmill Workflows` (webhook URL + signing secret), `Apprise Notifications` (Slack/Email/Discord/Telegram), and `Report Exports`.
   - Each card clearly notes: *"Requires human approval before running"*.

### Just-in-Time Extensibility Prompt
When `ResearchPlanner` detects a domain pack whose `suggested_transforms` (e.g., `sec_edgar` or `healthcare_npi_cms`) are available but not enabled for the project, render a single dismissible inline banner in `AnalysisRail`:
> `Healthcare NPI & Academic data pack matches this topic.` **[Enable & enrich]** · `Dismiss`

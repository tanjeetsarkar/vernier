# Vernier v1.0 — Behavior-Driven UX, Information Architecture & In-App Branding Specification

**Status:** Normative Design & Frontend Specification  
**Target Codebase:** `web/src/` (React 19 + TypeScript + Tailwind CSS v4 + ECharts + `@xyflow/react`)  
**Core Design Mandate:** Zero option overload. Users should never wonder which tab to click. They ask a question or drop arbitrary data, and Vernier automatically organizes the evidence and renders a clear visual insight.

---

## 1. Audit of Current v0.3 Layout & Consolidation Plan

Vernier v0.3 currently exposes **5 top-level views** (`Sources & Datasets`, `Research Thread`, `Visual Canvas`, `Decisions Log`, `Investigation Board`) plus **3 floating drawers** (`SemanticPanel`, `LearningDrawer`, `TrustDrawer`). This forces users to manage internal artifacts instead of focusing on their question.

### Exact Component Migration Map

| v0.3 Component / View | v1.0 Destination | Behavioral Rationale |
| :--- | :--- | :--- |
| `EmptyThreadHome.tsx` | **Primary Landing Canvas (`AskSurface.tsx`)** | First screen is a calm, single input bar: type a query, paste a URL/RSS, or drag-and-drop CSV/Parquet/PDF. |
| `ThreadChat.tsx` + `ActivityTimeline.tsx` + `RunCard.tsx` | **Workspace Left Rail (`AnalysisRail.tsx`)** | Collapsible 380px rail showing concise Q&A, live step status ("Searching web… Organizing data… Rendering chart"), and inline `ApprovalCard`. |
| `ViewCanvas.tsx` (`views/*`) | **Workspace Primary Stage (`InsightStage.tsx`)** | Mandatory visual output takes 65–75% of screen width. Every run immediately renders its `ViewSpec` here—never hidden in a separate tab. |
| `ProjectWorkbench.tsx` (`investigation/*`) | **Secondary Mode Toggle inside `InsightStage.tsx`** | Accessible via a quiet segmented control (`Visuals` / `Evidence Graph` / `Raw Data`) on the stage header—no separate top-level tab. |
| `SourcesPanel.tsx` + `FreshnessStrip.tsx` | **Top-Level `Data` View (`DataHub.tsx`)** | Unified view for connected files, URLs, RSS feeds, `dlt` connectors, sync health badges, and DLQ errors. |
| `DecisionsLog.tsx` + `DecisionCheckIn.tsx` + `ApprovalCard.tsx` | **Top-Level `Actions` View (`ActionHub.tsx`)** | Pending HITL approvals, executed n8n/Apprise actions, recurring watches, and outcome check-ins. |
| `TrustDrawer.tsx` | **Contextual Slide-Over (triggered from any chart/citation)** | Opens only when user clicks *"Verify sources & SQL"* on a visual card. |
| `SemanticPanel.tsx` + `LearningDrawer.tsx` | **Contextual Popover / Inline Action on `RunCard` + Settings** | Users click *"Save as trusted metric"* or *"Fix SQL rule"* right when they see an answer; bulk management moves under `Data -> Metrics & Rules`. |

---

## 2. Behavior-Driven Information Architecture (3 Destinations Only)

The top navigation bar (`WorkspaceBar.tsx`) MUST contain **strictly 3 destinations** plus a project switcher and subtle theme/profile menu. Do not add more top-level tabs.

1. **`Workspace` (Default)** — Ask, auto-organize, visualize, and inspect evidence.
2. **`Data`** — Manage datasets, URLs, RSS feeds, `dlt` connectors, freshness health, DLQ quarantine, and saved metrics/rules.
3. **`Actions`** — Approve pending HITL actions, view Decisions Log, configure n8n/Apprise workflows, and manage recurring Watches.

### 2.1 Progressive Disclosure States in `Workspace`

Implement exactly **two visual states** in `Workspace` so new users see zero clutter:

#### State A: Idle / New Thread (`AskSurface.tsx`)
- Centered single column (`max-w-2xl`), generous whitespace.
- Vernier mark + calm prompt: *"What do you want to make sense of?"*
- **Unified Omnibox**:
  - Textarea for natural-language question OR pasting a URL/RSS link.
  - Paperclip / drag-and-drop zone accepting `.csv`, `.parquet`, `.json`, `.pdf`, `.docx`.
  - **Zero dropdowns or settings visible by default.** If the user has existing project datasets, show a single subtle pill below the box: `Using 2 project sources · Web search ready`.
- Below the omnibox: at most **3 auto-generated starter insight chips** (from `starters.py`) when data exists, or 3 clean example prompts when the project is empty.

#### State B: Active Insight Split-Workbench (`WorkspaceSplit.tsx`)
Triggered automatically the moment a user submits a query or drops a file:
- **Left Pane (`AnalysisRail`, 360px–400px desktop, collapsible to 48px icon rail; bottom sheet on mobile):**
  - Shows user query, live compact status pill (`Searching web -> Structuring 4 sources -> Chart ready`), concise 2–4 sentence synthesis with inline `[1]` citations, and any pending `ApprovalCard`.
  - Bottom docked compact follow-up input (still supports drag-and-drop to add more data mid-investigation).
- **Main Stage (`InsightStage`, flex-1, 65–75% width):**
  - **Stage Header**: Quiet segmented switch (`Insights` | `Evidence Graph` | `Data`) + two subtle action buttons (`Export / Act` and `Verify`).
  - **`Insights` Mode (Default)**: Displays the **mandatory auto-created `ViewSpec`s** in a clean, airy Bento/grid layout (primary chart or comparison matrix at top, supporting KPI strip or structured brief alongside). Every visual card has a tiny footer bar: `Source: <dataset or N web pages>` + `Inspect SQL / Citations` (opens `TrustDrawer`) + `Pin / Watch`.
  - **`Evidence Graph` Mode**: Renders the existing ELK `@xyflow/react` investigation graph showing how web sources, datasets, and claims connect (and highlighting contradictions).
  - **`Data` Mode**: Renders `@tanstack/react-table` showing the exact Silver Parquet or web-extracted table backing the current visualization.

### 2.2 Mobile Layout (`< 768px`, `MobileNav.tsx`)
- Bottom bar has strictly **3 tabs**: `Workspace`, `Data`, `Actions`.
- Inside `Workspace`, the **Visual Insight** renders on top (full width), and the conversation/follow-up input lives in a draggable `BottomSheet.tsx`—keeping visuals front-and-center even on phones.

---

## 3. In-App Branding System: **Vernier**

### 3.1 Brand Identity & Voice
- **Name:** **Vernier** (Subtitle only on login/about: *Precision Visual Intelligence*).
- **Metaphor:** A **Vernier caliper**—an instrument with two scales that aligns coarse observations with fine measurement to produce an exact, trustworthy reading.
- **Visual Personality:** Calm, editorial, tactile, scientific precision. High-contrast warm paper surfaces, crisp 1px hairline borders, generous whitespace, muted brass and deep teal accents. **Explicitly forbid** neon gradients, purple-pink AI glows, pulsing robot icons, and marketing buzzwords.
- **Microcopy Voice:** Direct, calm, factual, action-oriented.
  - Use *"Organizing 4 sources…"*, *"Chart built from 1,240 rows"*, *"Approve webhook to n8n"*.
  - Never use *"AI Magic!"*, *"Thinking deeply…"*, *"Supercharge your data"*.

### 3.2 Design Tokens (`web/src/index.css` — Tailwind CSS v4 `@theme`)

Paste this exact `@theme` block into `web/src/index.css`. All components MUST use these semantic tokens—no hardcoded random hex values.

```css
@import "tailwindcss";

@theme {
  /* Typography */
  --font-sans: "Plus Jakarta Sans", "Inter", system-ui, -apple-system, sans-serif;
  --font-mono: "JetBrains Mono", ui-monospace, SFMono-Regular, monospace;

  /* Light Mode Surfaces (Warm Editorial Paper) */
  --color-canvas: #FAF9F6;
  --color-surface: #FFFFFF;
  --color-surface-subtle: #F3F1EC;
  --color-border: #E5E2DC;
  --color-border-strong: #CFCAC0;

  /* Light Mode Text */
  --color-ink: #18181B;
  --color-ink-muted: #52525B;
  --color-ink-subtle: #71717A;

  /* Brand Accents (Precision Teal + Caliper Brass) */
  --color-brand: #0F766E;          /* Primary action, active focus, main chart series */
  --color-brand-hover: #115E59;
  --color-brand-soft: #CCFBF1;
  --color-accent: #B45309;         /* Brass highlight, HITL approval badge, secondary series */
  --color-accent-soft: #FEF3C7;

  /* Semantic Status */
  --color-ok: #15803D;
  --color-ok-soft: #DCFCE7;
  --color-warn: #B45309;
  --color-warn-soft: #FEF3C7;
  --color-danger: #B91C1C;
  --color-danger-soft: #FEE2E2;

  /* Radii & Elevation */
  --radius-card: 12px;
  --radius-control: 8px;
  --radius-pill: 9999px;
}

.dark {
  --color-canvas: #0F1419;
  --color-surface: #161D24;
  --color-surface-subtle: #1E2730;
  --color-border: #2A3540;
  --color-border-strong: #3B4958;
  --color-ink: #F4F4F5;
  --color-ink-muted: #A1A1AA;
  --color-ink-subtle: #71717A;
  --color-brand: #2DD4BF;
  --color-brand-hover: #14B8A6;
  --color-brand-soft: #134E4A;
  --color-accent: #F59E0B;
  --color-accent-soft: #451A03;
}
```

### 3.3 ECharts Visualization Palette (`web/src/lib/chartTheme.ts`)

Every auto-generated ECharts visualization MUST apply this theme so charts feel native to Vernier:

```ts
export const VERNIER_CHART_COLORS = [
  "#0F766E", // Precision Teal (Primary)
  "#B45309", // Caliper Brass (Comparison)
  "#2563EB", // Cobalt Ink
  "#64748B", // Slate Steel
  "#059669", // Emerald Metric
  "#DC2626", // Alert Vermilion
] as const;

export const VERNIER_ECHARTS_BASE = {
  color: VERNIER_CHART_COLORS,
  backgroundColor: "transparent",
  textStyle: { fontFamily: "Plus Jakarta Sans, Inter, sans-serif" },
  grid: { left: 48, right: 20, top: 36, bottom: 36, containLabel: true },
  tooltip: {
    trigger: "axis",
    backgroundColor: "#18181B",
    borderColor: "#2A3540",
    textStyle: { color: "#FAF9F6", fontSize: 12 },
  },
};
```

### 3.4 In-App Brand Mark (`web/src/components/VernierLogo.tsx`)

A geometric Vernier-scale SVG mark (calibrated tick lines aligned to a brass cursor):

```tsx
export function VernierLogo({ size = 24, showWordmark = true }: { size?: number; showWordmark?: boolean }) {
  return (
    <div className="inline-flex items-center gap-2.5 select-none">
      <svg
        width={size}
        height={size}
        viewBox="0 0 32 32"
        fill="none"
        xmlns="http://www.w3.org/2000/svg"
        aria-label="Vernier logo"
      >
        <rect x="2" y="2" width="28" height="28" rx="7" className="fill-surface stroke-border-strong" strokeWidth="1.5" />
        {/* Main ruler scale */}
        <line x1="7" y1="12" x2="25" y2="12" className="stroke-ink" strokeWidth="1.5" strokeLinecap="round" />
        <line x1="9" y1="8" x2="9" y2="12" className="stroke-ink-muted" strokeWidth="1.5" strokeLinecap="round" />
        <line x1="14" y1="9" x2="14" y2="12" className="stroke-ink-muted" strokeWidth="1.5" strokeLinecap="round" />
        <line x1="19" y1="8" x2="19" y2="12" className="stroke-brand" strokeWidth="2" strokeLinecap="round" />
        <line x1="23" y1="9" x2="23" y2="12" className="stroke-ink-muted" strokeWidth="1.5" strokeLinecap="round" />
        {/* Vernier sliding scale */}
        <line x1="7" y1="20" x2="25" y2="20" className="stroke-ink" strokeWidth="1.5" strokeLinecap="round" />
        <line x1="12" y1="20" x2="12" y2="23" className="stroke-ink-muted" strokeWidth="1.5" strokeLinecap="round" />
        <line x1="19" y1="16" x2="19" y2="24" className="stroke-accent" strokeWidth="2.2" strokeLinecap="round" />
        <line x1="24" y1="20" x2="24" y2="23" className="stroke-ink-muted" strokeWidth="1.5" strokeLinecap="round" />
      </svg>
      {showWordmark && (
        <span className="font-semibold tracking-tight text-ink text-base">Vernier</span>
      )}
    </div>
  );
}
```

---

## 4. Strict Screen-by-Screen UI Rules (Preventing Clutter)

1. **Maximum Controls Rule:** No card or toolbar may display more than **3 primary controls** at once. Secondary controls (delete, raw JSON, duplicate) belong inside an overflow `...` menu.
2. **Inline Provenance Over Modals:** Every `ViewSpec` card displays a single-line trust strip (`1,240 rows · 3 sources · Verified SQL`)—clicking it opens `TrustDrawer`.
3. **Zero Empty Dead-Ends:** Every empty state (`DataHub`, `ActionHub`, `InsightStage`) must present **one clear primary button** (e.g., *"Drop a file or paste a URL"*, *"Connect n8n webhook"*).
4. **Live Pipeline Progress:** When a user drops a file or pastes a URL inside `AskSurface`, do NOT redirect them to the `Data` tab. Show a compact inline pill (`Ingesting sales.csv -> Validated 4,120 rows`) and immediately run their query + render the visualization in `InsightStage`.

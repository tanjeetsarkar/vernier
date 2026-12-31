# Vernier v1.2 — UI Declutter, Futuristic Motion, Workspace Continuity & Smart Report Patching Specification

**Status:** Normative Build Specification (builds on `main` after v1.1 M6–M10)  
**Target Builders:** Implementation engineers and low-reasoning coding models (Helium / Hydrogen class). Follow every file path, CSS rule, and Python/TypeScript contract verbatim.

---

## 1. Non-Negotiable v1.2 Frontend & Continuity Invariants

1. **Zero Lost State on Workspace or Tab Switch:** Switching from Project A -> Project B -> Project A, or navigating `Workspace -> Data -> Actions -> Workspace`, MUST restore the exact active chat thread, Living Report, active stage view (`Report` / `Ontology` / `Data`), and scroll position without flashing back to `AskSurface`.
2. **Update Before Create on Living Reports:** On every follow-up chat turn, the backend MUST check whether an existing `ReportBlock` already covers the request before appending a new block. Singleton blocks (`executive_summary`, `kpi_strip`, `pros_cons`, primary `comparison_matrix`) MUST update/merge in place—never duplicate.
3. **Zero Heavy Animation Libraries:** Use GPU-composited CSS (`transform`, `opacity`) + lightweight `web/src/styles/motion.css` (< 5 KB). Never install Three.js, Lottie, GSAP, or heavy particle engines. Always respect `@media (prefers-reduced-motion: reduce)`.
4. **Strict Component Declutter:** Retire all superseded v0.2/v0.3 components listed in Section 2 so the codebase stays lean and easy to maintain.

---

## 2. Full UI Component Audit & Declutter Plan (`web/src/components/`)

### 2.1 Components to Delete (Superseded Legacy Files)
Remove these 10 files and update any barrel exports or dead imports:
- `web/src/components/EmptyThreadHome.tsx` (replaced by `AskSurface.tsx`)
- `web/src/components/ProjectWorkbench.tsx` (replaced by `WorkspaceSplit.tsx`)
- `web/src/components/ViewCanvas.tsx` (replaced by `ReportCanvas.tsx`)
- `web/src/components/investigation/InvestigationBoard.tsx` (replaced by `OntologyCanvas.tsx`)
- `web/src/components/investigation/InvestigationCanvas.tsx` (replaced by `OntologyCanvas.tsx`)
- `web/src/components/investigation/EntityNodeCard.tsx` (replaced by `OntologyNodeCard.tsx`)
- `web/src/components/investigation/SelectiveExpandSheet.tsx` (replaced by `NodeDetails.tsx` expand CTA)
- `web/src/components/investigation/TransformPanel.tsx` (replaced by `ExtensionsCatalog.tsx`)
- `web/src/components/views/GraphView.tsx` (replaced by `OntologyCanvas.tsx`)
- `web/src/components/views/EgoExplorerView.tsx` (replaced by `OntologyCanvas.tsx`)

### 2.2 Components to Consolidate
- Fold `SourcesPanel.tsx`, `FreshnessStrip.tsx`, and `SemanticPanel.tsx` cleanly as internal sections of `DataHub.tsx` (remove standalone route usage).
- Fold `DecisionsLog.tsx` and `DecisionCheckIn.tsx` cleanly inside `ActionHub.tsx`.
- Keep `LearningDrawer.tsx` strictly accessible from `Data -> Metrics & Rules` (or Admin panel), never floating on the main `Workspace` screen.

---

## 3. Seamless Workspace Continuity Architecture

### 3.1 Backend Project State Snapshot (`src/omni_bi/api/routes/projects.py`)

Add a single hydration endpoint so switching workspaces never requires 4 waterfall fetches or loses the active thread:

```python
# GET /v1/projects/{project_id}/state
class ProjectSessionState(BaseModel):
    project_id: str
    active_thread_id: str | None
    stage_mode: Literal["report", "ontology", "data"] = "report"
    report: LivingReport | None = None
    messages: list[dict[str, Any]] = Field(default_factory=list)
    ontology_node_count: int = 0
```

- Persist `last_active_thread_id` and `last_stage_mode` on the `projects` table (Alembic migration `0004_v1_2_session_and_governance.py`).
- Update `projects.last_active_thread_id` automatically whenever a run starts or a thread is created in that project.
- Add `PATCH /v1/projects/{project_id}/state` accepting `{active_thread_id?, stage_mode?}` to save user navigation state silently.

### 3.2 Frontend Workspace Session Cache (`web/src/lib/workspaceSession.ts`)

Create a per-project cache so switching workspaces feels instantaneous (0ms flicker) while refreshing silently in the background:

```ts
export interface CachedWorkspaceState {
  projectId: string;
  activeThreadId: string | null;
  stageMode: "report" | "ontology" | "data";
  railCollapsed: boolean;
  reportVersion: number | null;
  updatedAt: number;
}

const MEMORY_CACHE = new Map<string, CachedWorkspaceState>();
const STORAGE_KEY = "vernier:workspace_sessions:v1";

export function getCachedWorkspace(projectId: string): CachedWorkspaceState | null {
  const mem = MEMORY_CACHE.get(projectId);
  if (mem) return mem;
  try {
    const raw = JSON.parse(localStorage.getItem(STORAGE_KEY) || "{}");
    return raw[projectId] ?? null;
  } catch {
    return null;
  }
}

export function saveCachedWorkspace(state: CachedWorkspaceState): void {
  MEMORY_CACHE.set(state.projectId, state);
  try {
    const raw = JSON.parse(localStorage.getItem(STORAGE_KEY) || "{}");
    raw[state.projectId] = state;
    localStorage.setItem(STORAGE_KEY, JSON.stringify(raw));
  } catch {
    // ignore storage quota errors
  }
}
```

### 3.3 `App.tsx` Rendering Rule (Zero Unmounting Loss)
- Only render `AskSurface.tsx` when `activeThreadId === null && report === null` (or when the user clicks **`+ New Research`**).
- When switching top-level tabs (`Workspace <-> Data <-> Actions`), keep `WorkspaceSplit` state preserved in the parent/cache so returning to `Workspace` immediately displays the exact report, chat history, and any running SSE stream.

---

## 4. Intelligent Report Block Matching & In-Place Updating

### 4.1 Deterministic Block Resolver (`src/omni_bi/reports/block_matcher.py`)

Before `apply_report_patches()` executes any `append_block` operation, run `resolve_patch_operation(report, patch)`:

```python
import re
from omni_bi.reports.models import BlockKind, LivingReport, ReportBlock, ReportPatch

SINGLETON_KINDS = {
    BlockKind.EXECUTIVE_SUMMARY,
    BlockKind.KPI_STRIP,
    BlockKind.PROS_CONS,
    BlockKind.COMPARISON_MATRIX,
    BlockKind.ONTOLOGY_SNAPSHOT,
}


def _tokenize(text: str) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9]+", text.lower()) if len(t) > 2}


def _similarity(a: str, b: str) -> float:
    ta, tb = _tokenize(a), _tokenize(b)
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def resolve_patch_operation(report: LivingReport, patch: ReportPatch) -> ReportPatch:
    """Prevents duplicate report blocks by matching singleton kinds or similar existing titles."""
    if patch.op != "append_block":
        return patch

    # 1. Exact block_id match -> always update in place
    for block in report.blocks:
        if block.block_id == patch.block_id:
            return patch.model_copy(update={"op": "update_block"})

    # 2. Singleton kind match -> merge/update existing block instead of duplicating
    if patch.kind in SINGLETON_KINDS:
        for block in report.blocks:
            if block.kind == patch.kind:
                return patch.model_copy(update={"op": "update_block", "block_id": block.block_id})

    # 3. Semantic title/topic overlap for narrative_section or chart (>= 0.55 Jaccard)
    if patch.title:
        best_block: ReportBlock | None = None
        best_score = 0.0
        for block in report.blocks:
            if block.kind == patch.kind:
                score = _similarity(block.title, patch.title)
                if score > best_score:
                    best_score = score
                    best_block = block
        if best_block is not None and best_score >= 0.55:
            return patch.model_copy(update={"op": "update_block", "block_id": best_block.block_id})

    # 4. Genuinely new topic -> allow append_block
    return patch
```

### 4.2 Smart Merge Behavior Inside `patcher.py`
When `update_block` targets an existing block:
- **`pros_cons`:** Deduplicate and merge new `pros[]` and `cons[]` lists with existing items rather than wiping prior points.
- **`comparison_matrix`:** Upsert rows by entity name and union new columns so adding a new competitor enriches the same table.
- **`narrative_section` / `executive_summary`:** Replace or append refined markdown while **unioning** `source_ids` so prior citations are never lost.
- **`chart`:** Update series/data in place when the same metric is refined; create a new chart block only when the metric/axis represents a distinct analytical dimension.

---

## 5. Lightweight Futuristic Precision Motion System (`web/src/styles/motion.css`)

Import `web/src/styles/motion.css` in `web/src/index.css`. All animations run strictly on GPU-composited properties (`transform`, `opacity`) for 60fps on desktop and mobile.

```css
/* Vernier v1.2 — Precision Optical Instrument Motion */
:root {
  --ease-caliper: cubic-bezier(0.22, 1, 0.36, 1);
  --dur-fast: 160ms;
  --dur-base: 260ms;
  --dur-slow: 420ms;
}

/* 1. Report block materialization & brass patch shimmer */
@keyframes vernier-block-enter {
  from { opacity: 0; transform: translateY(10px) scale(0.99); }
  to   { opacity: 1; transform: translateY(0) scale(1); }
}

@keyframes vernier-patch-pulse {
  0%   { box-shadow: inset 3px 0 0 0 var(--color-accent), 0 0 0 1px var(--color-accent-soft); }
  100% { box-shadow: inset 3px 0 0 0 transparent, 0 0 0 1px var(--color-border); }
}

.v-block-enter {
  animation: vernier-block-enter var(--dur-base) var(--ease-caliper) both;
}

.v-block-updated {
  animation: vernier-patch-pulse 2.4s var(--ease-caliper) forwards;
}

/* 2. Active research facet optical scanner sweep */
@keyframes vernier-scan-sweep {
  0%   { transform: translateX(-100%); }
  100% { transform: translateX(200%); }
}

.v-scanner-pill {
  position: relative;
  overflow: hidden;
}

.v-scanner-pill::after {
  content: "";
  position: absolute;
  inset: 0;
  width: 50%;
  background: linear-gradient(90deg, transparent, color-mix(in srgb, var(--color-brand) 22%, transparent), transparent);
  animation: vernier-scan-sweep 1.6s linear infinite;
}

/* 3. Radial ontology node bloom */
@keyframes vernier-node-bloom {
  from { opacity: 0; transform: scale(0.86); }
  to   { opacity: 1; transform: scale(1); }
}

.v-node-bloom {
  animation: vernier-node-bloom var(--dur-slow) var(--ease-caliper) both;
}

/* 4. Stage tab glide & workspace fade */
@keyframes vernier-stage-in {
  from { opacity: 0; transform: translateY(4px); }
  to   { opacity: 1; transform: translateY(0); }
}

.v-stage-transition {
  animation: vernier-stage-in var(--dur-fast) var(--ease-caliper) both;
}

/* Accessibility: zero motion for users who prefer reduced motion */
@media (prefers-reduced-motion: reduce) {
  .v-block-enter,
  .v-block-updated,
  .v-scanner-pill::after,
  .v-node-bloom,
  .v-stage-transition {
    animation: none !important;
    transition: none !important;
  }
}
```

### Mobile Motion & Tactile Ergonomics (`< 768px`)
- **`BottomSheet.tsx`:** Support 3 tactile snap heights (`18%` peek input bar, `55%` split view, `92%` full chat) with CSS `transition: transform 240ms var(--ease-caliper)` on touch release.
- **`MobileNav.tsx`:** Active tab pill slides smoothly beneath the active icon (`transform: translateX(...)`), keeping thumb navigation crisp and lightweight.

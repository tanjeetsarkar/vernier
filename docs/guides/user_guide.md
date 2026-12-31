# Vernier User Guide

**Vernier** is a self-hosted, local-first visual intelligence workbench. Drop data files, paste URLs or RSS feeds, or ask a plain-English question — Vernier acquires and organizes the evidence, runs read-only SQL and search, renders charts or structured briefs, and asks your approval before taking any external action.

> **Keeping this guide current.** Screenshots live in `docs/images/` and are produced by `web/e2e/guide.shots.ts` (`cd web && npm run build && npm run screenshots`). `tests/unit/test_docs.py` verifies every link, setting, plugin, CLI command, step kind, and step status; see [developer_guide.md §14](developer_guide.md#14-keeping-the-guides-in-sync).

## Contents
1. [Quick start](#1-quick-start)
2. [Navigate Vernier](#2-navigate-vernier)
3. [Add data](#3-add-data)
4. [Ask and verify](#4-ask-and-verify)
5. [Act, watch, and decide](#5-act-watch-and-decide)
6. [Extensions & Research Packs](#6-extensions--research-packs)
7. [Integrate external services](#7-integrate-external-services)
8. [Privacy, web search, and auth](#8-privacy-web-search-and-auth)
9. [Docker and operations](#9-docker-and-operations)
10. [Reference](#10-reference)

---

## 1. Quick start

### Docker Compose (default v2.0 runtime)
Vernier runs via **Docker Compose / Kubernetes** backed by **PostgreSQL 17 (`pgvector`)**, **Redis** (Streams + Pub/Sub), and **MinIO / S3**—no local `uv run omni-bi serve` or SQLite database is needed:

```bash
cp .env.example .env                    # set LLM_* and INTERNAL_JWT_SECRET (>= 32 chars)
docker compose up -d --build            # starts postgres, redis, minio, migrate, worker, api
# open http://127.0.0.1:8000
```

Enable optional services with Compose profiles:

```bash
docker compose --profile search up -d                        # SearXNG web search
docker compose --profile docs up -d                          # Docling Serve PDF/DOCX parser
docker compose --profile actions up -d                       # n8n workflow automation (:5678)
docker compose --profile search --profile docs --profile actions up -d
```

For PostgreSQL database backups in v2.0, use `pg_dump` (or managed cloud PITR snapshots) alongside S3/MinIO bucket versioning; `omni-bi backup` archives local artifacts and writes its audit event directly to PostgreSQL when `STORE_BACKEND=postgres`. All CLI commands (`omni-bi doctor`, `omni-bi worker`, `omni-bi admin *`) run inside the container against PostgreSQL:

```bash
docker compose exec vernier-api omni-bi doctor
docker compose exec vernier-api omni-bi admin export-audit --out /data/audit.jsonl
```

### Use OpenRouter
On startup, Vernier automatically seeds two default entries in `llm_providers` (without overwriting existing rows):
- **`openrouter`** with model **`openrouter/free`** (`enabled: true`, empty key — Vernier boots cleanly without `LLM_API_KEY` set so you can paste your key directly in **Settings → Models & Providers**).
- **`ollama-local`** with embedding model **`nomic-embed-text`** pointing at `EMBEDDING_BASE_URL` (default `http://localhost:11434/v1`).

Admins can add additional providers (`openai`, `openrouter`, `anthropic`, `gemini`, `azure`, `openai_compat`), models, and Fernet-encrypted API keys from **Settings → Models & Providers** — or configure bootstrap defaults in `.env` and restart:

```dotenv
LLM_PROVIDER=openrouter
LLM_API_KEY=<your OpenRouter API key>
LLM_MODEL=openai/gpt-4.1-mini
EMBEDDING_MODEL=openai/text-embedding-3-small
EMBEDDING_DIM=1536
```

Match `EMBEDDING_DIM` to your embedding model. If you change embedding models, point `OMNI_DATA_DIR` to a fresh directory and re-ingest. All Harness LLM calls route through Core's zero-trust gateway (`LLM_GATEWAY_MODE=core`, `POST /internal/v1/llm/chat`) so provider API keys never leave `vernier-api`.

### Demo mode (no model required)
Replay a scripted investigation to explore the UI offline:

```bash
uv run omni-bi ingest local_dataset --params '{"path": "tests/fixtures/sample_sales.csv"}'
uv run omni-bi ingest rss_news      --params '{"path": "tests/fixtures/sample_news.xml"}'
LLM_PROVIDER=mock OMNI_MOCK_SCRIPT=tests/fixtures/mock_script_northeast.json OMNI_MOCK_DELAY_MS=600 \
  uv run omni-bi serve
```

Ask any question (or click a starter chip) to watch the run stream live. Restart `serve` to replay.

---

## 2. Navigate Vernier

![AskSurface idle omnibox](../images/workbench-empty.png)

### Starter Briefs (60-second onboarding)
Launch a pre-populated dossier in under 3 seconds with **zero LLM calls** — each Starter Brief creates an isolated project with real bundled CSV/PDF evidence, a `v1` **Living Brief**, a **Connections** ontology graph, and 2 active Tier-A **Playbooks**. In **`DEPLOYMENT_MODE=hosted`**, new workspaces open directly on the Starter Briefs gallery; in **`DEPLOYMENT_MODE=self_hosted`**, the centered omnibox stays primary with a compact **"Try a sample dossier"** toggle. Viewing the catalog is open to `viewer`+; launching requires **`analyst`+**.

![Starter Briefs 60-second onboarding gallery](../images/starter-pack-gallery.png)

The header has **strictly 3 primary destinations**, a project switcher, `+ New`, a **Playbooks & Packs plug icon** (formerly *Extensions*), a **Settings gear icon**, and a quick profile/theme menu (`⋮`):

| Area | Purpose |
| :--- | :--- |
| **`Workspace`** *(default)* | Ask questions, drop files, paste URLs/RSS, type **`/`** to pick an active **Playbook**, pick an allowlisted model via the **Model Selector pill**, inspect the **Living Brief** & **Connections** graph, and verify SQL/citations. |
| **`Evidence & Data`** *(Data)* | Manage datasets, documents, URLs/feeds, Medallion sync health, DLQ quarantine replay, and **Metrics & Rules**. |
| **`Monitors & Queue`** *(Actions)* | Approve pending HITL actions, manage recurring **Watches**, audit **Decisions & check-ins**, and view action channels. |
| **Playbooks & Packs icon (plug)** | Open **Playbooks & Packs** (formerly *Extensions & Research Packs*) to toggle/build domain Research Packs, author or import `SKILL.md` Playbooks, check connector readiness, test MCP tool servers, and inspect approval-gated actions. |
| **Settings icon (gear)** | Open the role-gated **Settings workspace**: `My Preferences` (`viewer`+), `Project Settings` (`analyst`+), and Admin-only `Models & Providers`, `Limits & Budgets`, `Users & Quotas`, `Security, Playbooks & Audit`, and `Usage & Audit Log`. |
| **Quick menu (`⋮`)** | Rename project, toggle **Include Global Knowledge**, opt in to public web search (Admin), switch **Light / Dark** theme, jump to Admin settings, or enter an optional `OMNI_API_KEY`. |

![Vernier header bar](../images/workspace-bar.png)

- **Projects** isolate sources, threads, and decisions. Your first upload or question auto-names an untitled project; rename it to lock the name.
- **On phones (`< 768px`)**, a 3-tab bottom bar with a sliding active indicator pill mirrors `Workspace`, `Data`, and `Actions`. Tapping **`Open thread`** opens the Analysis & follow-up sheet above the bottom bar (with safe-area padding so the **Ask** input stays unobstructed), and bottom panels snap cleanly across **18%** (peek), **55%** (split), and **92%** (full) heights via touch drag or handle tap.

![Mobile Workspace with 3-tab bottom bar](../images/mobile-canvas.png)

---

## 3. Add data

Add sources directly inside **`Workspace`** (drop or attach files, or paste a URL/RSS link into the omnibox with inline progress — no tab switching) or manage them in **`Data`**.

![DataHub sources and schema view](../images/sources-panel.png)

| Input | Handling |
| :--- | :--- |
| `.csv`, `.tsv`, `.parquet`, `.json`, `.jsonl` | Validated through the Medallion Bronze → Silver Parquet pipeline (`local_dataset`); malformed rows go to DLQ instead of failing the whole import. |
| `.pdf`, `.docx`, `.pptx`, `.html` | Stored raw (Bronze) and parsed via `docling_parser` (`DOCLING_URL` when configured; falls back locally to `pypdf` for PDF and XML extraction for DOCX). |
| `.xml`, `.rss`, `.atom` or page URLs | Deduplicated and indexed for keyword + vector search (`rss_news`, `web_url`) with `ETag`/`Last-Modified` state and provenance. |

### Auto-digest & starter chips
As soon as data lands, `Workspace` shows a compact digest card, headline KPI strip, and up to **3 starter chips**.

![Auto-digest card and starter chips](../images/auto-digest-home.png)

### Metrics & Rules
Open **`Data → Metrics & Rules`** to define endorsed metrics (`SUM(revenue)`), glossary terms, and trusted SQL queries. Endorsed entries guide future answers; projects with **Include Global Knowledge** enabled also inherit endorsed global glossary terms.

### Pipeline health & DLQ replay
Each dataset in **`Data`** shows its latest Medallion stage (`ready`, `degraded`, `failed`) with a **Sync** button. If any rows were quarantined, the **DLQ Quarantine** panel lets admins replay them after fixing the schema or source.

---

## 4. Ask and verify

Submitting a question, URL, or file transitions smoothly from the centered omnibox to the split workbench. When an Admin has enabled **Allow user model override** in **Settings → Limits & Budgets**, you can pick any allowlisted chat model per run using the compact **Model Selector pill** (`ModelSelectorPill`) next to the prompt box; disallowed models return `HTTP 403` and unconfigured providers (e.g., OpenRouter before an API key is saved) return `HTTP 503`. External tool payloads (web pages, document snippets, CSV values, and script stdout) are quarantined inside `<untrusted_data>` tags before reaching the model, and prompts follow a 5-layer grounded structure (Constitution → Workspace/Evidence → Living Brief Blueprint → Pack/Skills → Bounded Memory & Constraints) with prompt-cache breakpoints.

- **Left `AnalysisRail` (collapsible):** compact live status pill, **`+ New Research`** button (starts a fresh research thread in the same project while preserving prior history until you submit), **Research angles checklist** (when multi-facet research runs: `✓` covered/done, `⟳` pending, `○` skipped/blocked, plus `+ Add angle`), optional dismissible **domain-pack suggestion pill** (*Enable & enrich* / *Dismiss*), step timeline, concise cited summary, inline approval card, and follow-up box (*"Ask a follow-up to update this report & ontology…"* — supports drag-and-drop).
- **Right `InsightStage`:** segmented switch for **`Report`** *(default)*, **`Ontology · N`** (with live entity count badge), and **`Data`** (read-only table preview backed by Silver Parquet), plus a **version dropdown** (`v1..vN`) and **Export** (`PDF` / `DOCX` / `Markdown` / `HTML` + Fact-Check Appendix toggle) button.
- **Workspace continuity:** Switching between projects or navigating **`Workspace` ↔ `Data` ↔ `Actions`** restores each project's active chat thread, Living Report, selected stage tab (`Report` / `Ontology` / `Data`), rail collapse state, and scroll position without flashing back to the initial prompt screen. Reloading the browser reopens your last-selected project and hydrated session state (falling back to Default Workspace if that project was archived or removed).

![WorkspaceSplit completed run with chart](../images/run-completed.png)

Every completed run is guaranteed to emit at least one visual (`view_created` before `run_completed`) and updates the project's versioned **Living Report** (`report_patched`). If the model doesn't call `create_view`, Vernier deterministically synthesizes a `kpi_strip`, `chart`, `table`, or `brief`.

### Living Report (`Report` tab)
The default `Report` view displays a coordinated multi-block editorial dossier built across turns (never overwritten from scratch on follow-ups):

- **Blocks:** `executive_summary`, `kpi_strip`, `comparison_matrix`, `chart`, `pros_cons` (2-column **Strengths** vs. **Risks & Cons**), `narrative_section`, and `ontology_snapshot` (top connected entities with **`Open full Ontology →`**). Any extra run visuals not already inside the report (such as `table`, `graph`, `card_list`, `ego_explorer`, or `anomaly_card`) appear below the report under **Additional Run Visuals**.
- **Canonical Outline & `ReportBlueprint` (`Outline` button):** Open **`Outline`** in the report toolbar to inspect or edit the report's canonical Table of Contents (`GET`/`PUT /v1/projects/{id}/report/blueprint`). Drag or use **↑/↓** buttons to reorder slots, rename titles, edit purposes, pick a merge policy (`merge_in_place`, `append_subpoint`, `replace`), pin `preferred_viz_types` chips from the 27-chart catalog, or **Lock** a slot so AI runs never overwrite it—staging a reviewable suggestion instead. Saving Outline shows confirmation directly above **`Save Outline`**, prunes stale auto-derived charts when unpinned, derives up to **3** compatible pinned charts per slot without duplicating KPI strips (normalizing same-unit KPI figures such as `USD $M` or `INR ₹ Cr`, excluding calendar years/ranges/mixed units, and using the group average as the `bullet` reference marker), and materializes empty `comparison_and_entities` (`network_graph`) and `visual_analysis` (ontology entity-type breakdown) slots on web/document research reports.
- **Incremental updates & smart merging:** When a follow-up run reconciles from `v1` to `v2`, untouched `v1` blocks stay intact and updated slots display a brass **`Updated in v2`** badge (auto-clears after 10 seconds or click to dismiss). Follow-ups route into matching blueprint slots instead of creating duplicate `followup_vN` sections—deduplicating strengths/risks, upserting comparison matrix rows/columns, and unioning citations and source IDs.
- **What Changed & Why (`Changes` button):** Click **`Changes`** in the report toolbar to compare any two versions (`v0 → v1`, `v1 → v2`, …) with trigger reason (`user_run`, `watch`, `batch`, `manual_edit`), KPI delta badges (`+14.2%`, `-24.6%`), before/after excerpts, newly cited sources, and **Apply suggestion / Dismiss** controls for pending `locked_suggestion` cards.
- **Persistent Claim Verification (`Verify`):** Every report section footer includes **`Verify`**, even after page reload or on older report versions. Clicking it opens the **Verify Claim Drawer** (`GET /v1/projects/{id}/report/blocks/{block_id}/provenance`) showing the exact read-only SQL queries (with Copy), immutable Silver Parquet `snapshot_id`s with expandable 5-row previews, chart backing metadata, source documents (fetch timestamp, SHA hash, page hints, and quoted excerpts), and triggering run caveats.
- **Version history & Fact-Check export:** Switch between `v1`, `v2`, … using the version selector in the stage header, or click **`Export`** to download the active (or historical) report as **PDF** (`.pdf`), **Word** (`.docx`, with embedded 2× PNG charts), **Markdown** (`.md`), or self-contained, escaped **HTML** (`.html`, with inline vector SVGs). Toggle **Include Fact-Check Appendix** (default initialized from **Settings → My Preferences**) to append every citation ID, SQL query, Silver Parquet `snapshot_id`, document quote/URL/timestamp, and caveat flag. Exports run fully offline with zero external fetches.
- **Block actions:** Each block footer offers **`Verify`** (opens the Trust Drawer scoped to that block's sources) and **`Ask about this`** (prefills the follow-up box with that section's title). Each rich visualization also offers **`Inspect Data`** showing its backing SQL query, Silver Parquet `snapshot_id`, and underlying rows.

![Report Outline and Blueprint Drawer with locked slot and preferred chart chips](../images/report-blueprint-drawer.png)

![Living Report displaying diverse ECharts visualizations across blueprint slots](../images/report-rich-visuals.png)

![What Changed and Why diff view with KPI deltas and locked suggestion](../images/report-diff-view.png)

![Verify Claim Drawer with backing SQL, Silver snapshot, and sample rows](../images/verify-claim-drawer.png)

![Export menu with PDF, DOCX, Markdown, HTML and Fact-Check Appendix toggle](../images/export-menu-appendix.png)

#### Supported `RichVizSpec` chart catalog (27 types)

| Category | Chart types (`preferred_viz_types`) |
| :--- | :--- |
| **Trend & Time** | `line`, `multi_line`, `area`, `stacked_area`, `step_line` |
| **Comparison** | `bar`, `grouped_bar`, `stacked_bar`, `horizontal_bar`, `lollipop`, `bullet` |
| **Composition & Flow** | `treemap`, `sunburst`, `sankey`, `waterfall`, `funnel` |
| **Distribution & Correlation** | `scatter`, `bubble`, `heatmap`, `boxplot`, `histogram` |
| **Relational & Geo** | `network_graph`, `geo_choropleth`, `geo_point_map`, `timeline_gantt` |
| **Executive Summary** | `kpi_sparkline_grid`, `comparison_matrix` |

### Ontology Explorer (`Ontology` tab)
Click **`Ontology`** in `InsightStage` to explore typed domain entities and directed semantic relationships extracted across turns (without raw document/snippet clutter):

- **Concentric radial layout:** Focal **`Subject`** sits at the center (`Ring 0`), direct market/ecosystem relations (`Competitor`, `Organization`, `Feature`, `Ingredient`, `Product`) on `Ring 1`, and supporting attributes (`Strength`, `Risk`, `Metric`, `Person`, `Attribute`) on `Ring 2`.
- **Anti-hairball cap:** Shows at most **25 entities** ranked by mentions and connections (displays a `Showing top 25 of N entities` pill when more exist).
- **Filters & Cross-Topic bridging:** Filter by `All`, `Competitors`, `Pros & Cons`, or `Ecosystem`, and toggle **`Cross-Topic`** to highlight entities shared with other Vernier projects.
- **Inspect & expand:** Click any entity node to open its slide-over inspector with aliases, *Outgoing*/*Incoming* labeled relationships (`COMPETES_WITH`, `HAS_RISK`, `MADE_BY`, …), verbatim source quotes, and **`Research deeper on "<label>"`** (starts a targeted follow-up run that updates both the report and ontology).

![Focal radial Ontology Explorer](../images/ontology-canvas.png)

### Citations & Trust Drawer
- Click any numbered pill (`[1]`, `[2]`) to see the exact retrieved SQL rows or document excerpt.
- Click **`Verify sources & SQL`** (or **`Verify`** in the stage header / block footer) to open the slide-over drawer with executed read-only SQL (**Copy**), row coverage, applied filters, passages, and caveats (`partial_coverage`, `stale_source`, `low_confidence`, `source_blocked`, `unverified_claim`).
- Click **`Save as trusted metric`** on a completed SQL run to endorse its query for reuse.

### Step kinds & statuses

| Kind | Meaning | Status | Meaning |
| :--- | :--- | :--- | :--- |
| `routing` | Picks sources and explains why (source plan). | `running` | Currently executing. |
| `probe` | Checks schemas, values, docs, or organizes web evidence. | `ok` | Completed cleanly. |
| `llm` | Chooses the next tool or drafts the answer. | `error` | Failed; outcome notes why. |
| `tool` | Runs SQL, search, fetch, view creation, or decision recording. | `skipped` | Skipped by policy or relevance. |
| `action` | Requests approval or runs an approved side effect. | `cancelled` | Stopped by the user. |
| `synthesis` | Legacy step kind kept for historical run logs (no longer emitted for new runs). | — | — |

### Views

| Kind | Best for |
| :--- | :--- |
| `kpi_strip` | 1–6 headline metrics with delta and sparkline. |
| `chart` | ECharts bar, line, area, pie, or scatter plots (light/dark Vernier theme + mobile readout bar). |
| `table` | Pinned-column grid (cards + detail sheet on phones). |
| `card_list` | Entity cards with status pill and detail drawer. |
| `comparison_matrix` | Side-by-side comparison of 2–6 options with winner highlight. |
| `anomaly_card` | Flagged deviation with observed vs. expected range and follow-up prompt. |
| `graph` | Compact node/relation summary card inside reports and decisions (use the `Ontology` tab for the interactive radial graph). |
| `ego_explorer` | Focal entity badge and grouped one-hop connection chips. |
| `brief` | Structured cited Markdown summary. |

---

## 5. Act, watch, and decide

- **Approvals (HITL):** Side-effecting actions (`export_report`, `webhook`, `trigger_workflow`, `notify`) always pause for approval bound to the SHA-256 digest of their exact JSON arguments. Approve or reject inline in **`Workspace`** or inside **`Actions`**.
- **Workflow & Notification Channels:** Set `WORKFLOW_WEBHOOK_URL` (+ optional `WORKFLOW_WEBHOOK_SECRET` for HMAC-SHA256 `X-Vernier-Signature`) to trigger **n8n** / **Windmill**, or `APPRISE_URLS` to notify Slack, Teams, Discord, Telegram, Email, or PagerDuty.
- **Recurring Watches:** In **`Actions`**, attach a cron schedule to any endorsed SQL query. The worker re-evaluates it on schedule and after linked `pipeline_sync` refreshes, highlighting metric changes inside **`Decision check-in`** without overwriting human review notes.
- **Decisions Log:** Filter recorded recommendations by confidence (`low`, `medium`, `high`), inspect linked evidence and views, and record outcome check-ins (**Pending**, **Confirmed**, **Partial**, **Wrong**).
- **System Learning:** Open from **`Data → Metrics & Rules → Review System Learning`** to review suggested SQL patterns, judgment rules (with optional **Promote to Global** and **Rollback**), source reliability, and reusable playbooks.

![Decisions log with linked evidence](../images/decisions-log.png)
![System Learning drawer](../images/learning-drawer.png)

---

## 6. Extensions & Research Packs

Click the **plug icon** (`Extensions & Packs`) in the top-right header bar to open the Extensions Catalog slide-over. It organizes Vernier's extensibility into **4 plain-English categories**:

1. **Research Packs (Domain Blueprints):** Pre-built angles, entity types, and transform suggestions matched automatically to your query. Toggle any pack on/off (persisted in SQLite) or click **`+ Create Custom Pack`** (4 fields: Pack name, Trigger keywords, Research angles, Entity types):

   | Pack | Trigger examples | Focus angles |
   | :--- | :--- | :--- |
   | **General Intelligence** | *(default fallback)* | Overview, key metrics, alternatives, reviews, pros/cons. |
   | **Medicine & Healthcare** | `medicine`, `drug`, `tablet`, `mg`, `dosage`, `therapy`, `vaccine` | Mechanism, clinical efficacy, generics, patient reviews, side effects. |
   | **Software & SaaS** | `software`, `saas`, `framework`, `database`, `tool`, `platform`, `api` | Capabilities, benchmarks, competitors, pricing/integrations, developer reviews. |
   | **Companies & Markets** | `company`, `stock`, `revenue`, `market`, `earnings`, `startup`, `valuation` | Business model, financials, competitors, analyst sentiment, strengths/risks. |

2. **Data Connectors:** Live status dots (`Ready`, `Connected`, `Local fallback`, `Search not configured`, `Optional profile`) for Local Files, Web & RSS Monitors, `dlt` Connectors, and Docling PDF/Office Parser.
3. **External Tools (MCP):** Lists configured MCP servers and provides a **Test an MCP Server** form (`Server name` + `URL` → **`Test & Discover Tools`**). Vernier checks read-only annotations and flags any mutating/destructive tools as `Blocked (mutating)`.
4. **Actions & Alerts:** Displays status for **n8n / Windmill Workflows**, **Apprise Notifications**, and **Report Exports** — each clearly labeled *Requires human approval before running*.

> **Just-in-time suggestions:** When a research run matches a domain pack with suggested enrichment transforms, `AnalysisRail` shows a single dismissible banner (*`<Pack>` pack matches this topic. `Enable & enrich` · `Dismiss`*).

![Extensions & Research Packs catalog](../images/extensions-catalog.png)

### Visual Builders: Playbooks vs. Research Packs
Vernier separates reusable **how-to workflows** from **domain blueprints**:

- **Playbooks (`Playbooks (Skills)` → `+ Create Playbook`):** Step-by-step reusable procedures packaged as standard `SKILL.md` bundles (**`agentskills.io` · Claude Code** compatible). Use the **Guided Builder** to pick allowed tools, preview live `SKILL.md` YAML/Markdown + estimated token count, attach an optional reference doc or Tier-B helper script, run **Test Playbook** (`POST /v1/skills/dry-run`), and publish to your project (`analyst`+) or globally (`admin`). Type **`/`** in the Ask bar or follow-up box to pick and insert any active Playbook via the slash picker.
- **Research Packs (`Extensions & Packs` → `Open Pack Builder`):** Domain blueprints defining trigger keywords, research angles, entity/relation types, and default **Living Brief** `blueprint_slots` (title, merge policy, and `preferred_viz_types`). New projects using a pack automatically inherit its slot outline.

![Visual Playbook Builder with live SKILL.md preview and dry-run validation](../images/playbook-builder-modal.png)

![Visual Research Pack Builder with default Living Brief blueprint slots](../images/research-pack-builder.png)

### Install and enable Claude Code or agentskills.io skills

In addition to built-in Python plugins and Research Packs, Vernier supports installing **Claude Code plugins** (`.claude-plugin/plugin.json`) and **`agentskills.io` / Hermes skills** (`SKILL.md`) at runtime over HTTP with **zero pod restarts**.

> **UI status:** You can browse, install (`.zip` or GitHub bundles), inspect diffs, and review learned drafts either from **Extensions → Skills & Plugins** (see [Bulk Batches & Self-Learning Skills](#bulk-batches--self-learning-skills-v20-phase-5)) or via the REST API (`curl` or interactive Swagger UI at `http://127.0.0.1:8000/docs`).

#### 1. Supported package formats

| Format | Detection marker | Supported contents |
| :--- | :--- | :--- |
| **Claude Code plugin** | `.claude-plugin/plugin.json` | `name`, `displayName`, `version`, `description`, `skills/*/SKILL.md`, `commands/*.md`, `agents/*.md`, `hooks/hooks.json`, `.mcp.json`, `scripts/*`, `references/*`, `assets/*`. |
| **`agentskills.io` / Hermes skill** | `SKILL.md` at root or `skills/<name>/SKILL.md` | YAML frontmatter (`name`, `description`, optional `allowed-tools` as list or space/comma string) + Markdown instructions + optional `references/`, `assets/`, `scripts/`. |

GitHub-style archives with a single wrapping top-level folder (such as `repo-main/`) are stripped automatically. Accepted archive formats are `.zip`, `.tar.gz`, and `.tgz`.

Example minimal layout for a Claude Code plugin with a sandboxed script:

```text
expense-reports/
├── .claude-plugin/
│   └── plugin.json              # {"name": "expense-reports", "version": "1.0.0", "description": "..."}
├── skills/
│   └── file-expense/
│       ├── SKILL.md             # YAML frontmatter (name, description, allowed-tools) + instructions
│       ├── references/policy.md # Read via read_skill_file (<= 100 KB)
│       └── scripts/total.py     # Executed in vernier-sandbox (Tier B)
├── commands/audit.md            # Exposed as /expense-reports:audit in GET /v1/skills/commands
└── agents/reviewer.md           # Callable via delegate_subagent (max_depth=1)
```

#### 2. Trust tiers & approval policy

Vernier scans every uploaded or fetched bundle automatically and assigns one of three trust tiers:

| Trust tier | Trigger condition | Default status | Who can approve | Where it runs |
| :--- | :--- | :--- | :--- | :--- |
| `tier_a_declarative` | Only declarative files (`.md`, `.txt`, `.json`, `.yaml`, `.yml`, `.csv`, images) — no scripts, hooks, or `.mcp.json` | `draft` *(auto-activates only if `auto_enable=true` and `PLUGIN_ALLOW_AUTO_ACTIVATE_TIER_A=true`)* | `approver` or `admin` (`admin` if `scope=global`) | In-memory L0–L2 progressive disclosure inside `vernier-harness` |
| `tier_b_sandbox` | Contains `scripts/`, executable file bits, script extensions (`.py`, `.sh`, `.bash`, `.js`, `.mjs`, `.cjs`, `.ts`, `.ps1`, `.rb`), `hooks/hooks.json` entries, or unknown file extensions | `draft` | **`admin` only** | Isolated `vernier-sandbox` container (Python 3.12 + Node 22 + bash, read-only rootfs, zero secrets, no network egress) |
| `tier_c_mcp` | Contains `.mcp.json` | `draft` | **`admin` only** | Inventoried in `manifest_json` (HTTP/SSE URLs are SSRF-checked with warnings; stdio commands are flagged and not executed automatically) |

#### 3. Authenticate

If auth is enabled (`OMNI_AUTH_MODE=local` with password/required auth, `forward_auth`, or `oidc`), pass either your `OMNI_API_KEY` header or a logged-in session cookie jar:

```bash
export VERNIER_URL="http://127.0.0.1:8000"

# Option A: API key (maps to admin when OMNI_API_KEY is configured)
export AUTH_FLAG="-H X-API-Key:$OMNI_API_KEY"

# Option B: Local login session cookie (replace credentials)
curl -sS -c /tmp/vernier.cookies -X POST "$VERNIER_URL/v1/auth/login" \
  -H "Content-Type: application/json" \
  -d '{"email":"admin@example.com","password":"YOUR_PASSWORD"}'
export AUTH_FLAG="-b /tmp/vernier.cookies"
```

#### 4. Install a plugin or skill

Requires `analyst` or higher for `scope=project` (default), or `admin` for `scope=global`.

**Option A — Upload a local `.zip` (or `.tar.gz`/`.tgz`) bundle:**

```bash
curl -sS -X POST "$VERNIER_URL/v1/plugins/install" $AUTH_FLAG \
  -F "file=@./expense-reports.zip" \
  -F "scope=project" \
  -F "project_id=prj_default" \
  -F "auto_enable=false" | jq .
```

**Option B — Install from a GitHub repo slug or allowlisted HTTPS archive URL:**

Vernier fetches archives over SSRF-hardened HTTPS (it never runs `git clone`). Only hosts listed in `PLUGIN_GITHUB_ALLOWLIST` (default: `github.com`) are permitted.

```bash
curl -sS -X POST "$VERNIER_URL/v1/plugins/install" $AUTH_FLAG \
  -H "Content-Type: application/json" \
  -d '{
    "source_type": "git",
    "url_or_slug": "owner/repo",
    "ref": "main",
    "scope": "project",
    "project_id": "prj_default",
    "auto_enable": false
  }' | jq .
```

`source_type` accepts `"git"`, `"zip"`, `"hub"`, or `"agentskills"`. The response (`201 Created`) returns `plugin` (with `plugin_id`, `active_version`, `active_sha256`, `trust_tier`, `status`), `skills` (with `skill_id` formatted as `<plugin_id>:<skill_name>`), `warnings`, and `bundle_uri`.

> **Opt-in auto-activation for declarative Tier A skills:** Set `PLUGIN_ALLOW_AUTO_ACTIVATE_TIER_A=true` in `.env` (and pass `auto_enable=true`) if you want declarative-only skills to become `active` immediately on install. Tier B and Tier C plugins **always** land in `draft` until explicitly approved by an `admin`.

#### 5. Approve & enable (zero restarts)

Approve a `draft` plugin to activate it and broadcast a live reload event over Redis Pub/Sub (`vernier:control:plugins:reloaded`):

```bash
curl -sS -X POST "$VERNIER_URL/v1/plugins/expense-reports/approve" $AUTH_FLAG | jq .
```

Verify all `vernier-harness` replicas picked up the new bundle hash without restarting:

```bash
docker compose logs --tail=20 vernier-harness | grep "plugin.reloaded"
```

#### 6. Inspect installed plugins, skills, and commands

```bash
# List installed v2 plugins (separate from GET /v1/plugins which lists built-in Python plugins)
curl -sS "$VERNIER_URL/v1/plugins/installed?project_id=prj_default" $AUTH_FLAG | jq .

# Get full manifest, trust tier, and version_history for one plugin
curl -sS "$VERNIER_URL/v1/plugins/installed/expense-reports?project_id=prj_default" $AUTH_FLAG | jq .

# List active skills (filter optionally by ?status=draft|active|deprecated or ?plugin_id=...)
curl -sS "$VERNIER_URL/v1/skills?project_id=prj_default&status=active" $AUTH_FLAG | jq .

# List slash-command templates parsed from active plugins' commands/*.md
curl -sS "$VERNIER_URL/v1/skills/commands?project_id=prj_default" $AUTH_FLAG | jq .

# Read one skill's full SKILL.md and resource inventory
curl -sS "$VERNIER_URL/v1/skills/expense-reports:file-expense?project_id=prj_default" $AUTH_FLAG | jq .
```

#### 7. Upgrade, roll back, or disable

- **Upgrade:** Re-run `POST /v1/plugins/install` with a new archive for the same plugin name. Previous hashes stay in `manifest.raw_manifest.version_history` (up to 20 versions) and immutable `.tar.gz` bundles remain in `S3BlobStore` / `data/plugin_bundles/`. Re-approve to activate the new version.
- **Roll back to a prior bundle hash:**
  ```bash
  curl -sS -X POST "$VERNIER_URL/v1/plugins/expense-reports/rollback" $AUTH_FLAG \
    -H "Content-Type: application/json" \
    -d '{"bundle_sha256": "<64-char-hex-from-version-history>"}' | jq .
  ```
  Requires `admin` for `tier_b_sandbox`, `tier_c_mcp`, or `global` scope (`approver`+ for project-scoped `tier_a_declarative`).
- **Disable or delete:**
  ```bash
  curl -sS -X POST "$VERNIER_URL/v1/plugins/expense-reports/disable" $AUTH_FLAG | jq .
  curl -sS -X DELETE "$VERNIER_URL/v1/plugins/installed/expense-reports" $AUTH_FLAG -i
  ```
  Disabling marks the plugin `disabled` and its skills `deprecated`; deleting removes the plugin and its skills permanently (requiring `approver` for project Tier A or `admin` for Tier B/C/global). Both record audit events and broadcast hot-reload immediately.
- **Non-clobbering upgrades & diffs:** Uploading a new version of an already-`active` plugin stages it under `pending_upgrade` so the live version keeps serving until an approver/admin reviews `GET /v1/plugins/installed/<plugin_id>/diff` and calls `/approve`.
- **Lifecycle hooks:** Active Tier B plugins may define `SessionStart`, `PreToolUse`, `PostToolUse`, and `Stop` hooks in `hooks/hooks.json`; all run inside `vernier-sandbox`.

#### 8. How skills behave during runs

- **Progressive disclosure:** Active skills appear in the Level-0 catalog of `vernier-harness`. The agent loads full instructions with `load_skill`, reads `references/` or `assets/` (≤ 100 KB, symlinks blocked) with `read_skill_file`, runs Tier B scripts with `run_skill_script`, and calls `agents/*.md` templates with `delegate_subagent` (`max_depth=1`).
- **Path variables inside `SKILL.md` and scripts:** `${CLAUDE_PLUGIN_ROOT}` resolves to `/plugins/<plugin_id>/<bundle_sha256>` (mounted read-only) and `${CLAUDE_SKILL_DIR}` resolves to `/plugins/<plugin_id>/<bundle_sha256>/<skill_rel_dir>`. Inside `vernier-sandbox`, scripts receive an ephemeral `WORKSPACE_DIR` (`cwd` / `HOME`) with `out/` collected for artifacts.
- **Least-privilege tool intersection:** A skill's `allowed-tools` strictly intersects with caller capabilities and any already-loaded skills — loading a skill can **narrow** available tools, never widen them.
- **Deterministic run pinning:** Runs pin `{plugin_id: bundle_sha256}` at `INIT`, so upgrading a plugin mid-flight never breaks active runs; new runs pick up the updated version immediately.
- **Audit trail:** Every `plugin.installed`, `plugin.approved`, `plugin.disabled`, and `plugin.rolled_back` event is appended to `audit_events`.

#### 9. Common errors & troubleshooting

| Symptom / Status | Cause | Fix |
| :--- | :--- | :--- |
| `400` `path traversal` / `symlink` / `zip bomb` | Bundle contains `..`, absolute paths, symlinks, or exceeds size limits (`PLUGIN_MAX_BUNDLE_BYTES` / `PLUGIN_MAX_EXTRACTED_BYTES`). | Repackage without symlinks or extraneous files and keep bundles ≤ 50 MB compressed / 150 MB extracted. |
| `400` `host ... is not in PLUGIN_GITHUB_ALLOWLIST` or `blocked remote plugin URL` | Remote URL host is not allowlisted, uses `http://`, or resolves to a private/metadata IP. | Upload a `.zip` directly or add the trusted HTTPS host to `PLUGIN_GITHUB_ALLOWLIST`. |
| `403` on `/approve` or `/rollback` | Caller is not `admin` for `tier_b_sandbox`, `tier_c_mcp`, or `scope=global`. | Approve/roll back using an `admin` account or `OMNI_API_KEY`. |
| Skill installed, not used by agent | Plugin is still in `draft` status, scoped to a different `project_id`, or `vernier-harness` is not running. | Confirm `status == "active"` via `GET /v1/plugins/installed`, verify `project_id`, and check `docker compose logs vernier-harness`. |
| `script execution denied` | Tried to run a script from a `tier_a_declarative` or `draft` plugin. | Approve the Tier B plugin as `admin`; confirm `trust_tier == "tier_b_sandbox"` and `status == "active"`. |

### Bulk Batches & Self-Learning Skills (v2.0 Phase 5)

- **Unified Skills Catalog:** Open **Extensions → Skills & Plugins** to browse built-in domain skills (projected from Research Packs), manage installed plugins, install `.zip` or GitHub bundles, or switch to **Drafts & Learning** to inspect unified Markdown diffs and promote learned `SKILL.md` drafts (also surfaced inside **System Learning**, gated to `approver`/`admin`).
- **Bulk orchestration (`POST /v1/batches`):** Requires `BUS_BACKEND=redis` (returns `503` otherwise). Submit 1–500 `bulk_research` or `bulk_ingest` items with an `idempotency_key`, `max_in_flight`, and `max_retries` (`bulk_transform` returns `501` until transform batch execution is implemented):
  ```bash
  curl -sS -X POST "$VERNIER_URL/v1/batches?project_id=prj_default" $AUTH_FLAG \
    -H "Content-Type: application/json" \
    -d '{"job_type":"bulk_research","idempotency_key":"sweep-q4","max_in_flight":5,"max_retries":3,"items":[{"prompt":"Summarize vendor A"},{"prompt":"Summarize vendor B"}]}' | jq .
  ```
  Monitor via `GET /v1/batches/{batch_id}?project_id=prj_default` or cancel queued/running items via `POST /v1/batches/{batch_id}/cancel` (`409` if already completed, failed, or cancelled). Poison-pill items (invalid payloads or exhausted retries) are quarantined to `vernier:jobs:dlq` (`status: "dlq"`) without aborting sibling items (`batch.status: "partial_failed"`).
- **Self-learning governance:** The Hermes Reflector watches only structured run metadata (SQL error recoveries, 3x recurring tool sequences, and explicit reviewer feedback) — never raw web HTML or documents — and always saves proposals as `status: "draft"`. Nothing activates until an `approver` or `admin` approves it.

---

## 7. Integrate external services

All outbound actions (`trigger_workflow`, `notify`, `webhook`, `export_report`) always pause for human approval (HITL). For sensitive values (`workflow_webhook_url`, `workflow_webhook_secret`, `apprise_urls`), you can store them in `.env` **or** as Fernet-encrypted secret overrides (`OMNI_BI_MASTER_KEY`).

### n8n (Workflow automation with HMAC verification)
1. **Start n8n alongside Vernier** (or point at an existing n8n instance):
   ```bash
   docker compose --profile actions up -d
   ```
   Open `http://127.0.0.1:5678` and finish n8n's initial owner setup.
2. **Create a Webhook workflow in n8n:**
   - Add a **Webhook** trigger node: **HTTP Method** `POST`, **Path** `vernier-insight`, **Respond** `Immediately` (or `Using 'Respond to Webhook' Node`).
   - Activate the workflow and note the **Production URL** (inside Docker Compose, use the service hostname `http://n8n:5678/webhook/vernier-insight`; for a local `uv run omni-bi serve` process, use `http://127.0.0.1:5678/webhook/vernier-insight`).
3. **Configure Vernier (`.env`) and restart `vernier-api` / `vernier-worker`:**
   ```dotenv
   WORKFLOW_WEBHOOK_URL=http://n8n:5678/webhook/vernier-insight
   WORKFLOW_WEBHOOK_SECRET=replace-with-a-long-random-secret
   WORKFLOW_ALLOW_PRIVATE_HOSTS=true   # required for localhost / Docker-network targets
   ```
   For a public HTTPS n8n endpoint, leave `WORKFLOW_ALLOW_PRIVATE_HOSTS=false`.
4. **Payload sent by Vernier** (after you click **Approve** on `trigger_workflow`):
   ```json
   {
     "approval_id": "apr_...",
     "decision_id": "dec_...",
     "event": "vernier.insight",
     "metrics": {"q3_revenue": 279672},
     "project_id": "prj_default",
     "provenance_urls": ["https://news.example.com/2024/07/acme-port-strike"],
     "sent_at": "2026-12-25T10:00:00.000000+00:00",
     "summary": "Northeast Q3 revenue dipped 24.6% following port delays."
   }
   ```
   Vernier serializes keys sorted with compact separators (`sort_keys=True, separators=(",", ":")`) and sends the HMAC-SHA256 digest in header **`X-Vernier-Signature: sha256=<hex>`**.
5. **Verify the signature in an n8n `Code` node** (requires raw body enabled in the Webhook node options → *Raw Body*):
   ```javascript
   const crypto = require('crypto');
   const secret = $env.VERNIER_WEBHOOK_SECRET;
   const sig = ($input.first().json.headers['x-vernier-signature'] || '').trim();
   const rawBody = $input.first().binary?.data
     ? Buffer.from($input.first().binary.data.data, 'base64')
     : Buffer.from(JSON.stringify($input.first().json.body));
   const expected = 'sha256=' + crypto.createHmac('sha256', secret).update(rawBody).digest('hex');
   if (sig.length !== expected.length || !crypto.timingSafeEqual(Buffer.from(sig), Buffer.from(expected))) {
     throw new Error('Invalid X-Vernier-Signature');
   }
   return $input.all();
   ```
   *(Prefer forwarding raw UTF-8 bytes without re-serializing JSON, since key ordering and whitespace affect the HMAC digest.)*
6. **Connect downstream nodes** in n8n (Slack, Jira, Linear, Google Sheets, HubSpot, email) and verify delivery in **n8n → Executions**. In Vernier, **Extensions → Actions & Alerts** shows `n8n / Windmill Workflows: Ready`.

### Windmill
Use a Windmill webhook URL with the same `.env` variables (`WORKFLOW_WEBHOOK_URL`, `WORKFLOW_WEBHOOK_SECRET`, and `WORKFLOW_ALLOW_PRIVATE_HOSTS=true` for private hosts). Verify `X-Vernier-Signature` in Python:

```python
import hashlib, hmac

def verify_vernier_signature(raw_body: bytes, header_value: str, secret: str) -> bool:
    expected = "sha256=" + hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(header_value.strip(), expected)
```

### Apprise notifications (Slack, Discord, Telegram, Teams, Email, PagerDuty)
Set one or more comma- or newline-separated [Apprise](https://github.com/caronc/apprise) URLs in `APPRISE_URLS`:

```dotenv
# Examples (combine multiple with commas):
APPRISE_URLS=slack://TokenA/TokenB/TokenC/#analytics,discord://webhook_id/webhook_token
# Telegram:  tgram://bot_token/chat_id
# Email:     mailtos://user:pass@smtp.example.com?to=ops@example.com
# Teams:     msteams://TokenA/TokenB/TokenC/
```

Once configured, the `notify` action becomes available (still approval-gated) and **Extensions → Actions & Alerts** shows `Apprise Notifications: Ready`.

### MCP tool servers (Streamable HTTP, read-only)
1. Test any server first from **Extensions (plug icon) → External Tools (MCP) → Test & Discover Tools** (or `POST /v1/extensions/mcp/test`). Only tools without `destructiveHint=true` and without `readOnlyHint=false` are allowed.
2. Add the trusted server allowlist to `.env` and restart Vernier:
   ```dotenv
   MCP_ENABLED=true
   MCP_SERVERS_JSON='[{"name":"crm","url":"http://127.0.0.1:9000/mcp","allowed_tools":["lookup_account","search_notes"],"timeout_seconds":20,"max_output_chars":8000,"headers":{}}]'
   ```
   Approved tools register automatically as `mcp_<server>_<tool>` and appear as read-only candidates during routing.

### dlt Connectors (REST API, GitHub, Stripe, SQL, Filesystem)
Ingest incremental structured data into the Medallion Bronze → Silver Parquet pipeline via CLI or `POST /v1/ingest`:

```bash
# REST API
uv run omni-bi ingest dlt_connector --params '{
  "source_type": "rest_api",
  "dataset_name": "pricing_api",
  "source_config": {"url": "https://api.example.com/v1/plans", "data_path": "items", "cursor_field": "updated_at"}
}'

# GitHub issues (add Authorization header via encrypted secrets or env)
uv run omni-bi ingest dlt_connector --params '{
  "source_type": "github",
  "dataset_name": "repo_issues",
  "source_config": {"repo": "owner/repo", "resource": "issues"}
}'

# Stripe charges
uv run omni-bi ingest dlt_connector --params '{
  "source_type": "stripe",
  "dataset_name": "stripe_charges",
  "source_config": {"resource": "charges", "headers": {"Authorization": "Bearer sk_live_..."}}
}'
```

### Docling Serve & Web Search (SearXNG / Tavily / Exa)
- **Docling Serve (PDF/DOCX/PPTX layout parsing):** run `docker compose --profile docs up -d` and set `DOCLING_URL=http://docling:5001` (or `http://127.0.0.1:5001` locally; on Kubernetes/Helm set `docling.enabled: true`). Without it, Vernier falls back cleanly to local `pypdf`/DOCX XML extraction.
- **Public web search:** run `docker compose --profile search up -d` with `WEB_SEARCH_PROVIDER=searxng` (Compose sets `WEB_SEARCH_URL=http://searxng:8080` automatically; on Kubernetes/Helm set `searxng.enabled: true`, `env.webSearchProvider: "searxng"`, `env.webSearchAllowPrivateHosts: "true"`), **or** configure `WEB_SEARCH_PROVIDER=tavily` + `TAVILY_API_KEY` / `WEB_SEARCH_PROVIDER=exa` + `EXA_API_KEY`. On local `kind`, the app is served at `http://127.0.0.1:8000` (avoiding SearXNG `:8080`). Remember to also enable **Allow public web search** in the Settings menu (`⋮`).

---

## 8. Privacy, web search, and auth

- **Opt-in web search:** Disabled by default. Requires both a configured provider (`WEB_SEARCH_PROVIDER`) and toggling **Allow public web search** in the Settings menu. Queries are minimized (dataset names, column names, URLs, emails, IPs, and secret-like tokens are stripped). When coverage is `MISSING` or `PARTIAL`, Vernier fetches 3–5 public pages, stores raw Bronze blobs, indexes Silver documents, and extracts quantitative tables into `web_extracted_<run_id>`.
- **Blocked sources:** Respects `robots.txt` and rate limits; paywalls, logins, and challenges are recorded without bypassing. Supply permitted HTML/PDF/image copies via `POST /v1/projects/{id}/manual-clip`.
- **Read-only SQL & timeout:** Queries are restricted to `SELECT`/`WITH`, capped at `SQL_ROW_LIMIT`, and executed in isolated read-only DuckDB connections. Runs enforce `DEFAULT_TIMEOUT_SECONDS` (active time) and can be cancelled anytime.
- **Auth modes (`OMNI_BI_AUTH_MODE`):**
  - `local` *(default)*: open on localhost when `OMNI_ADMIN_PASSWORD_HASH` is unset and `OMNI_AUTH_REQUIRED=false`; enforces Argon2 login + signed session cookie once configured (or `OMNI_API_KEY` for programmatic access).
  - `forward_auth`: trusts `Remote-User` / `Remote-Email` / `Remote-Groups` from **Authelia**, **Authentik**, or **Caddy** (restricted to `OMNI_TRUSTED_PROXY_IPS` when set).
  - `oidc`: Authorization Code + PKCE (`S256`) login with JWKS verification for **Pocket ID** or **Keycloak**.
- **Project RBAC:** Hierarchical roles — `viewer` < `analyst` < `approver` < `admin` — enforced on every API route and mirrored in the UI (`GET /v1/auth/me` returns `user_id`, `role`, and `capabilities[]`).
- **Encrypted secrets:** Connector credentials and admin secret overrides are encrypted at rest with Fernet (`OMNI_BI_MASTER_KEY`).

### Role-based functionalities (permission matrix)

| Area | Action / Control | Viewer | Analyst | Approver | Admin |
| :--- | :--- | :---: | :---: | :---: | :---: |
| **Intelligence** | View reports, ontology, datasets, export MD/HTML, view project budget pill | Yes | Yes | Yes | Yes |
| **Research & Data** | Ask queries, run multi-facet research, upload files, add URL/RSS sources | No | Yes | Yes | Yes |
| **Research Packs** | Toggle or create project Research Packs *(configurable via `config/access.yaml`)* | No | Yes | Yes | Yes |
| **Runtime Plugins & Skills** | Install (`project` scope) / view plugins & skills (`POST /v1/plugins/install`, `GET /v1/skills*`) | View only | Yes | Yes | Yes |
| **Plugin Governance** | Approve/roll back `tier_a_declarative` (`approver`+); install `global` scope or approve/roll back `tier_b_sandbox` / `tier_c_mcp` (**`admin` only**) | No | No | Tier A / disable | **Yes (all tiers & global)** |
| **Actions (HITL)** | Approve or reject pending `ApprovalCard` actions, review adaptations, record outcomes | No | No | **Yes** | **Yes** |
| **LLM & Budgets** | View active LLM model info, update workspace settings, set token caps | No | No | No | **Admin only** |
| **Connectors & MCP** | Test/configure MCP servers (`allow_analyst_mcp_servers: false` by default), view env hints, manage encrypted secrets | No | No | No | **Admin only** |
| **System & Audit** | Manage users/roles, OIDC groups, DLQ replay, backups, audit logs, global usage dashboard | No | No | No | **Admin only** |

Non-admin users (`viewer`, `analyst`, `approver`) never see API key inputs, LLM model names, webhook secrets, MCP server URLs, MCP discovery forms, or the **Admin** section of the Settings menu (`⋮`). In **Extensions & Packs**, Admin-managed connectors (`dlt`, Docling, Web/RSS), MCP servers, and outbound Actions display read-only **`Enabled by Admin`** or **`Contact Admin to enable`** badges instead of setup hints.

![Extensions Catalog — Analyst read-only Admin lockouts](../images/extensions-analyst-lockout.png)

Admins can manage users, roles, limits, providers, security policies, and audit logs from the **Settings** workspace (gear icon) — or open **Settings (`⋮`) → Users, Budgets & Audit Log** to inspect monthly token usage, estimated USD cost, average run latency, DLQ rate, active routing models, and the append-only Audit Log (with one-click JSONL/CSV export). All 7 Settings sections are role-gated:
- **`My Preferences` (`viewer`+):** Theme (`light`/`dark`/`system`, synced live), allowlisted default model, export format defaults, personal MTD token/USD quota bars, and bounded `USER.md` (`≤ 1,375` chars).
- **`Project Settings` (`analyst`+):** Active Research Pack, enabled project skills, project budget status, and (Admin-only) web search toggle.
- **`Models & Providers` (`admin`):** Provider catalog (`openrouter` / `openrouter/free` and `ollama-local` / `nomic-embed-text` auto-seeded), Fernet-encrypted API key entry (masked on read), model allowlist flags, and SSRF-safe **Test Connection**.
- **`Limits & Budgets` (`admin`):** Live DB-backed `max_steps`, `max_tool_calls`, `max_tokens_per_run`, `wall_clock_seconds`, `llm_timeout_seconds`, `sandbox_timeout_seconds`, `max_report_slots`, default org/user monthly token & USD quotas, `warn_at_percent`, and **`allow_user_model_override`**, hot-reloaded across Core & Harness via Redis Pub/Sub (`vernier:control:settings:updated` + 30s safety poll).
- **`Users & Quotas` (`admin`):** Create local Argon2id users, change roles, lock/unlock, reset passwords, set default allowlisted model, and configure per-user monthly token/USD overrides (`NULL` inherits org default, `0` = unlimited; last active admin protected with `409`).
- **`Security & Skills` (`admin`):** DB-backed `plugin_allow_auto_activate_tier_a`, `require_hitl_for_actions`, `reflector_enabled`, MCP egress allowlist, and custom SSRF allow/deny lists.
- **`Usage & Audit Log` (`admin`):** Monthly token/USD telemetry, latency, DLQ rate, and redacted audit export.

When either a project or per-user monthly token/USD cap is reached, new runs return `HTTP 429` with header `X-Vernier-Budget-Scope: project|user`.

![Admin Console — Usage, Budgets, and Audit Log](../images/admin-panel.png)

![Classified Settings Workspace with Admin and Governance controls](../images/settings-workspace.png)

### How-to: manage users, roles, budgets, and audit logs

#### 1. Create local users and assign roles
In `local` auth mode, create accounts stored with Argon2id password hashes in `local_users` (every change writes an append-only `user.role_changed` event to `audit_events`):

```bash
# Interactive hidden password prompt
uv run omni-bi admin create-user --email alice@company.com --role viewer
uv run omni-bi admin create-user --email bob@company.com --role analyst

# Scripted / Docker Compose usage (--password-stdin avoids shell history leaks)
printf '%s\n' 'StrongPass!' | docker compose exec -T vernier-api \
  omni-bi admin create-user --email carol@company.com --role approver --password-stdin

# Change an existing user's role
uv run omni-bi admin set-role --email bob@company.com --role approver
```

To grant a user a higher role on a single project (in any auth mode), an Admin can call:

```bash
curl -X PUT http://127.0.0.1:8000/v1/projects/prj_default/memberships \
  -H "Content-Type: application/json" \
  -d '{"subject":"bob@company.com","role":"approver"}'
```

For `forward_auth` or `oidc`, configure group-to-role mappings in `OMNI_OIDC_ADMIN_GROUPS`, `OMNI_OIDC_APPROVER_GROUPS`, and `OMNI_OIDC_ANALYST_GROUPS` (or `config/access.yaml` `roles.oidc_group_map`).

#### 2. Tune extension permissions (`config/access.yaml`)
Edit `config/access.yaml` (mounted read-only at `/config` in Docker) and restart Vernier:

```yaml
extensions:
  allow_analyst_custom_packs: true   # set false to make Research Packs Admin-only
  allow_analyst_mcp_servers: false   # keep false to restrict MCP probes to Admins
```

#### 3. Set monthly token budgets and dual-model routing
Configure default model routing in `config/llm.yaml` (`models.primary` handles planning/synthesis; `models.fast` handles ontology triple extraction and rolling thread compression). **All operational limits, timeouts, and monthly token/USD budgets are managed exclusively by Admins in Settings → Limits & Budgets** (stored in PostgreSQL/SQLite `runtime_settings` and propagated live via Redis Pub/Sub with zero restarts — YAML limit keys are no longer supported):

```yaml
models:
  primary: "gpt-4o-mini"
  fast: "qwen2.5:3b"
  embedding: "nomic-embed-text"
```

Override a specific project's monthly cap with the CLI (`0` = unlimited):

```bash
uv run omni-bi admin set-budget --project prj_default --tokens 500000
```

When a project reaches `warn_at_percent`, an amber budget pill appears in the top bar. Once it reaches 100%, new runs return HTTP `429` until the next UTC month or until an Admin raises the cap.

#### 4. Review and export security audit logs
Admins can review `auth.login`, `auth.failed`, `user.role_changed`, `config.updated`, `secret.rotated`, `approval.decided`, `action.executed`, `mcp.registered` (`probe_only: true` on test discovery), and `backup.created` events from:
- **UI:** **Settings (`⋮`) → Users, Budgets & Audit Log → Audit Log** (`Export JSONL` / `Export CSV`).
- **API:** `GET /v1/admin/audit?format=jsonl` (or `csv` / `json`; filterable by `action`, `actor_id`, `project_id`, `since`, `limit`).
- **CLI:** `uv run omni-bi admin export-audit --out audit.jsonl` (or `--format csv`).

Sensitive keys (`password`, `api_key`, `secret`, `token`, `value`, `ciphertext`, etc.) are automatically redacted before persistence.

---

## 9. Docker and operations

Use the unified Python CLI (`vernier` / `omni-bi` — see [Unified CLI Guide](cli_guide.md)) or raw Docker Compose / Kubernetes commands. For full local `kind`, Helm v4, cloud GKE deployment, and **complete stop / data-wipe / cloud-teardown checklists**, see [Kubernetes Local & Production Guide](../operations/kubernetes_local_and_prod_guide.md).

The default Compose stack runs `migrate` (`alembic upgrade head`) → `vernier-worker` → `vernier-api`, sharing the `vernier_data` volume at `/data` and mounting `./config:/config:ro` (`OMNI_CONFIG_DIR=/config`) so edits to `config/*.yaml` or `config/prompts/planner.yaml` apply on container restart without rebuilding the image.

```bash
# First-time setup (generates minimal .env + starter config/*.yaml)
uv run omni-bi init

# Start, inspect, and tail logs
docker compose up -d --build
docker compose ps
docker compose logs -f vernier-api vernier-worker

# Health probes (unauthenticated) and operator diagnostics
curl -fsS http://127.0.0.1:8000/healthz      # liveness
curl -fsS http://127.0.0.1:8000/readyz       # DB + worker heartbeat (+ optional LLM check)
docker compose exec vernier-api omni-bi doctor

# Atomic backup & SHA-256 verified restore (tar.zst)
docker compose exec vernier-api omni-bi backup --out /data/backups
docker compose exec vernier-api omni-bi restore --in /data/backups/<archive>.tar.zst --force

# Run other CLI commands inside Compose
docker compose exec vernier-api omni-bi plugins

# Update or stop (keeps the vernier_data volume)
docker compose pull && docker compose up -d --build
docker compose down
```

Use `docker compose down -v` **only** if you want to permanently delete all stored data.

---

## 10. Reference

### Plugins
List active plugins and availability with `uv run omni-bi plugins` (or `docker compose exec vernier-api omni-bi plugins`).

| Plugin | Kind | Purpose | Approval |
| :--- | :--- | :--- | :---: |
| `local_dataset` | ingestor | CSV, TSV, Parquet, or JSON → Bronze/Silver Parquet. | — |
| `dlt_connector` | ingestor | Incremental `rest_api`, `sql_database`, `filesystem`, `github`, `stripe` via `dlt`. | — |
| `docling_parser` | ingestor | PDF, DOCX, PPTX, HTML via Docling Serve (`pypdf`/DOCX XML fallback). | — |
| `rss_news` | ingestor | RSS/Atom feeds with persisted `ETag`/`Last-Modified`. | — |
| `web_url` | ingestor | Public page text extraction with circuit breaker & conditional headers. | — |
| `list_sources` | tool | Lists datasets (columns) and documents. | no |
| `duckdb_sql` | tool | Read-only SQL over Silver Parquet snapshots. | no |
| `doc_search` | tool | Hybrid lexical + vector document search. | no |
| `web_fetch` | tool | Fetches an observed public URL with provenance. | no |
| `web_search` | tool | Opt-in minimized public web search (leads only). | no |
| `lookup_semantic` | tool | Searches endorsed metrics, glossary terms, and queries. | no |
| `create_view` | tool | Builds and persists any of the 9 view kinds. | no |
| `record_decision` | tool | Persists a decision linked to observed evidence. | no |
| `chart_spec`, `table_spec`, `graph_spec`, `brief_spec` | visualizer | Core chart, grid, graph, and Markdown renderers. | — |
| `kpi_strip_spec`, `card_list_spec`, `ego_explorer_spec`, `anomaly_card_spec`, `comparison_matrix_spec` | visualizer | Responsive mobile-first view renderers. | — |
| `export_report` | action | Writes a Markdown, HTML, PDF, or DOCX decision brief (+ optional Fact-Check Appendix) to `data/exports/`. | **yes** |
| `webhook` | action | Posts a decision summary to `WEBHOOK_URL`. | **yes** |
| `trigger_workflow` | action | HMAC-SHA256 signed event to n8n/Windmill (`WORKFLOW_WEBHOOK_URL`). | **yes** |
| `notify` | action | Multi-channel alert via Apprise (`APPRISE_URLS`). | **yes** |
| `sec_edgar` | transform | Public SEC issuer filings. | user |
| `rdap_ct` | transform | Public domain registration and CT logs. | user |
| `healthcare_npi_cms` | transform | Public NPPES/CMS provider records. | user |
| `wikidata_academic` | transform | Public Wikidata and academic records. | user |
| `local_exiftool` | transform | Offline metadata from project attachments. | user |
| `web_pivot` | transform | Public search pivot with checked acquisition. | user |
| `mcp_<server>_<tool>` | tool | Allowlisted read-only MCP tools (off by default). | no |

### CLI commands

| Command | Purpose |
| :--- | :--- |
| `omni-bi init [--dir DIR] [--non-interactive] [--force]` | Interactive 4-prompt wizard generating minimal bootstrap `.env` (`0600`), Fernet key, session secret, Argon2 admin hash, and starter `config/*.yaml`. |
| `omni-bi doctor [--config-dir DIR] [--env-file PATH] [--json]` | Run 8 automated checks: config schema (+ legacy `.env` warnings), Fernet key, DB migrations, worker heartbeat, LLM reachability, SearXNG/Docling health, disk space, and security posture. |
| `omni-bi admin create-user --email <e> --role <r>` | Create a local user account with an Argon2id password hash (`--password-stdin` or prompt) and log `user.role_changed`. |
| `omni-bi admin set-role --email <e> --role <r>` | Update a local user's role (`viewer`/`analyst`/`approver`/`admin`) and log `user.role_changed`. |
| `omni-bi admin set-budget --project <id> --tokens <n>` | Set a project's hard monthly LLM token cap (`0` = unlimited) and log `config.updated`. |
| `omni-bi admin export-audit --out <path> [--format jsonl\|csv]` | Export append-only security and governance audit events. |
| `omni-bi serve [--host H] [--port P]` | Run the FastAPI server and built web UI. |
| `omni-bi worker [--poll-interval S] [--heartbeat-interval S] [--drain-timeout S]` | Run the isolated background job worker loop. |
| `omni-bi ingest <plugin> --params '<json>'` | Run an ingestor locally (local paths permitted). |
| `omni-bi plugins` | List plugins, availability, and approval flags. |
| `omni-bi semantic export <path.yaml>` | Export Glossary & Metrics entries to YAML. |
| `omni-bi semantic import <path.yaml>` | Upsert Glossary & Metrics entries from YAML. |
| `omni-bi schema [--out openapi.json]` | Export the OpenAPI schema. |
| `omni-bi backup --out <dir>` | Create an atomic `.tar.zst` backup with SHA-256 manifest. |
| `omni-bi restore --in <file> [--target DIR] [--force]` | Verify and restore a `.tar.zst` backup archive. |
| `omni-bi version` | Print the installed version. |

### Configuration
Vernier uses a **3-layer modular configuration** (precedence: process env > `.env` > `config/*.yaml` > defaults). Only 5 bootstrap variables are needed in `.env` (`OMNI_AUTH_MODE` — alias of `OMNI_BI_AUTH_MODE`, `OMNI_BI_MASTER_KEY`, `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL`); optional tunable knobs and prompts live under `config/runtime.yaml`, `config/llm.yaml`, `config/agents.yaml`, `config/access.yaml`, and `config/prompts/planner.yaml`. All legacy `.env` variables below remain supported as overrides (see `.env.example` for a ready template).

| Setting | Default | Purpose |
| :--- | :--- | :--- |
| `OMNI_DATA_DIR` | `data` | Data directory (`/data` in Docker). |
| `DEPLOYMENT_MODE` | `self_hosted` | `self_hosted` or `hosted`; echoed into the Layer 1 system prompt workspace header. |
| `OMNI_API_KEY` | *(unset)* | Optional static key required in `X-API-Key`. |
| `OMNI_HOST` / `OMNI_PORT` | `127.0.0.1` / `8000` | Bind host and port for `serve`. |
| `LLM_PROVIDER` | `openai` | `openai`, `openrouter`, or `mock`. |
| `LLM_BASE_URL` / `LLM_API_KEY` / `LLM_MODEL` | Ollama / `ollama` / `qwen2.5:3b` | Chat endpoint, key, and tool-capable model. |
| `LLM_TIMEOUT_SECONDS` | `120` | Bootstrap per-call model timeout (live runtime overrides are managed in Settings → Limits & Budgets). |
| `ALLOW_PRIVATE_LLM_HOSTS` | `false` | Allow private/loopback hosts (e.g. Ollama/vLLM) during Admin **Test Connection** probes on `/v1/admin/providers/{id}/test` (enabled automatically in `compose.yaml`; link-local/cloud metadata IPs `169.254.0.0/16` and `fe80::/10` are always blocked). |
| `EMBEDDING_MODEL` / `EMBEDDING_DIM` | `nomic-embed-text` / `768` | Embedding model and vector size. |
| `EMBEDDING_BASE_URL` / `EMBEDDING_API_KEY` | *(unset)* | Optional separate OpenAI-compatible embeddings endpoint/key. |
| `OMNI_MOCK_SCRIPT` / `OMNI_MOCK_DELAY_MS` | *(unset)* / `0` | Mock script path and per-turn delay (ms). |
| `DEFAULT_TIMEOUT_SECONDS` | `180` | Per-run active safety timeout (seconds). |
| `TOOL_TIMEOUT_SECONDS` | `30` | Per-tool execution timeout. |
| `SQL_ROW_LIMIT` / `SQL_TIMEOUT_SECONDS` | `500` / `10` | Read-only SQL row cap and timeout. |
| `OMNI_AUTO_DIGEST_LLM` | `false` | Optional LLM polish for source digests (8 s cap). |
| `ROUTE_SEMANTIC_MAX_DISTANCE` | `0.55` | Cosine distance threshold for semantic-only routing hits. |
| `WEB_SEARCH_PROVIDER` / `WEB_SEARCH_URL` | `none` / *(unset)* | `none`, `searxng`, `tavily`, or `exa` (+ SearXNG URL). |
| `WEB_SEARCH_ALLOW_PRIVATE_HOSTS` | `false` | Allow private/Docker-network hosts for admin-configured SearXNG `WEB_SEARCH_URL` (enabled automatically in `compose.yaml`). |
| `WEB_SEARCH_MAX_RESULTS` | `5` | Max results per search. |
| `FETCH_MAX_BYTES` / `FETCH_TIMEOUT_SECONDS` | `2000000` / `15` | Public fetch size and timeout limits. |
| `OMNI_CONTACT_USER_AGENT` | Project contact UA | Crawler identity string. |
| `OMNI_PLAYWRIGHT_FALLBACK` | `false` | Opt-in sandboxed Chromium fallback for SPA shells. |
| `JINA_API_KEY` / `FIRECRAWL_API_KEY` | *(unset)* | Optional BYOK readers for explicit `web_url` calls. |
| `TAVILY_API_KEY` / `EXA_API_KEY` | *(unset)* | Keys for Tavily or Exa search providers. |
| `OPENALEX_API_KEY` / `NCBI_API_KEY` | *(unset)* | Optional keys for registry adapters. |
| `UPLOAD_MAX_BYTES` | `200000000` | Max HTTP upload size (bytes). |
| `WEBHOOK_URL` | *(unset)* | Target URL for legacy `webhook` action. |
| `WORKFLOW_WEBHOOK_URL` / `WORKFLOW_WEBHOOK_SECRET` | *(unset)* | n8n/Windmill webhook URL and HMAC secret (`trigger_workflow`). |
| `WORKFLOW_ALLOW_PRIVATE_HOSTS` | `false` | Allow private/Docker-network hosts for admin `WORKFLOW_WEBHOOK_URL`. |
| `APPRISE_URLS` | *(unset)* | Apprise notification destination URL(s) (`notify`). |
| `DOCLING_URL` / `DOCLING_TIMEOUT_SECONDS` | *(unset)* / `60` | Optional Docling Serve endpoint and timeout. |
| `EXPORT_TIMEOUT_SECONDS` / `EXPORT_MAX_CONCURRENCY` / `EXPORT_MAX_CHART_ROWS` | `45` / `2` / `100` | PDF/DOCX report export timeout, concurrent render semaphore, and max rows per chart SVG/PNG. |
| `OMNI_PLUGIN_DIRS` | *(empty)* | Extra trusted plugin directories (`:`-separated). |
| `OMNI_READYZ_REQUIRE_WORKER` / `OMNI_READYZ_CHECK_LLM` | `false` / `false` | Readiness checks for worker heartbeat and LLM `/models`. |
| `WORKER_POLL_INTERVAL_SECONDS` / `WORKER_HEARTBEAT_INTERVAL_SECONDS` | `1.0` / `15.0` | Worker queue poll and heartbeat intervals. |
| `WORKER_HEARTBEAT_TTL_SECONDS` / `WORKER_DRAIN_TIMEOUT_SECONDS` | `60.0` / `25.0` | Stale heartbeat threshold and graceful drain timeout. |
| `MCP_ENABLED` / `MCP_SERVERS_JSON` | `false` / `[]` | Read-only MCP bridge toggle and server allowlist. |
| `OMNI_BI_AUTH_MODE` | `local` | `local`, `forward_auth`, or `oidc`. |
| `OMNI_BI_MASTER_KEY` | *(unset)* | Fernet master key for encrypted secrets at rest. |
| `OMNI_SESSION_SECRET` | *(unset)* | Optional HMAC secret for session cookies. |
| `OMNI_ADMIN_USERNAME` / `OMNI_ADMIN_PASSWORD_HASH` | `admin` / *(unset)* | Local login username and Argon2 password hash. |
| `OMNI_AUTH_REQUIRED` | `false` | Require login cookie in `local` mode even without password hash. |
| `OMNI_TRUSTED_PROXY_IPS` | *(empty)* | Trusted proxy IPs/CIDRs for `forward_auth`. |
| `OMNI_OIDC_ISSUER` / `OMNI_OIDC_CLIENT_ID` | *(unset)* | OIDC issuer URL and client ID. |
| `OMNI_OIDC_CLIENT_SECRET` / `OMNI_OIDC_REDIRECT_URI` | *(unset)* | Optional OIDC client secret and callback URL. |
| `OMNI_OIDC_ADMIN_GROUPS` / `OMNI_OIDC_APPROVER_GROUPS` / `OMNI_OIDC_ANALYST_GROUPS` | *(empty)* | Comma-separated group-to-role mappings. |
| `STORE_BACKEND` / `BLOB_BACKEND` / `BUS_BACKEND` | `postgres` / `s3` / `redis` | v2.0 Docker/K8s defaults (`sqlite` / `local` / `memory` retained for offline unit tests only). |
| `OMNI_DATABASE_URL` | *(unset)* | PostgreSQL 17 + `pgvector` DSN (`DATABASE_URL` accepted as alias). |
| `PG_POOL_MIN_SIZE` / `PG_POOL_MAX_SIZE` | `2` / `10` | `asyncpg` connection pool bounds. |
| `REDIS_URL` | *(unset)* | Redis URL for Pub/Sub SSE fan-out and Streams queues. |
| `REDIS_STREAM_MAXLEN` / `REDIS_CLAIM_IDLE_MS` | `50000` / `120000` | Approximate stream retention cap and `XAUTOCLAIM` idle threshold (ms). |
| `S3_ENDPOINT_URL` / `S3_BUCKET` / `S3_REGION` | *(unset)* / `vernier` / `us-east-1` | S3 / MinIO endpoint, bucket, and region. |
| `S3_ACCESS_KEY` / `S3_SECRET_KEY` | *(unset)* | S3 / MinIO credentials. |
| `S3_USE_PATH_STYLE` / `S3_AUTO_CREATE_BUCKET` | `true` / `true` | Path-style addressing (MinIO) and bucket auto-creation. |
| `INTERNAL_JWT_SECRET` | *(unset)* | Required (`>= 32` chars) HS256 signing key for `X-Vernier-Principal` JWTs on `/internal/v1/*`. Fails closed (`503`) when unset. |
| `INTERNAL_JWT_TTL_SECONDS` | `900` | Lifetime (seconds, 60–3600) of minted internal principal JWTs (refreshed via `POST /internal/v1/auth/refresh`). |
| `INTERNAL_SERVICE_TOKEN` | *(unset)* | Optional shared token required in `X-Vernier-Service-Auth` alongside the JWT on `/internal/v1/*`, and **mandatory** for `POST /internal/v1/auth/reissue` (`503` when unset). |
| `INTERNAL_RPC_ENABLED` | `true` | Master toggle for Core's `/internal/v1/*` gateway (returns `503` when `false`). |
| `HARNESS_MODE` | `inprocess` *(Compose: `remote`)* | Run agent loops inside `vernier-api` (`inprocess`, used by offline unit tests) or dispatch via Redis Streams to standalone `vernier-harness` (`remote`, default in `compose.yaml`). |
| `PLUGIN_MAX_BUNDLE_BYTES` | `50000000` | Maximum compressed size (bytes) accepted by `POST /v1/plugins/install`. |
| `PLUGIN_MAX_EXTRACTED_BYTES` | `150000000` | Maximum total uncompressed bundle size (zip-bomb guard). |
| `PLUGIN_ALLOW_AUTO_ACTIVATE_TIER_A` | `false` | When `true`, allows `auto_enable=true` to activate declarative Tier A plugins immediately; Tier B/C always require `admin` approval. |
| `PLUGIN_GITHUB_ALLOWLIST` | `github.com` | Comma-separated HTTPS hostnames allowed for remote plugin archive installs. |
| `SANDBOX_URL` | *(unset; Compose: `http://vernier-sandbox:8090`)* | Internal URL of the zero-secret `vernier-sandbox` warm pool. |

### Internal Service RPC (`/internal/v1/*`) — Operator Notes

In v2.0, `vernier-core` mounts the internal RPC gateway on port `8000` under `/internal/v1/*` (Phase 6 Helm templates can optionally isolate it onto a dedicated internal port `8081`). **Never expose `/internal/v1/*` through a public Ingress or reverse proxy.**

- **Fail-closed auth**: All 12 routes require a valid HS256 `X-Vernier-Principal` JWT signed with `INTERNAL_JWT_SECRET` (`>= 32` chars) plus optional `X-Vernier-Service-Auth` (`INTERNAL_SERVICE_TOKEN`). If the secret is unset or `INTERNAL_RPC_ENABLED=false`, every route returns `503`.
- **Routes (12 total)**: 11 in `internal_rpc.py` — `GET /internal/v1/tools` (schema discovery so Harness never imports `omni_bi`), `POST /internal/v1/tools/execute`, `POST /internal/v1/actions/execute` (requires approved `approval_id`, constant-time SHA-256 `args_digest`, and atomic CAS replay guard), `POST /internal/v1/runs/{run_id}/commit` (with mandatory `ViewSpec` fallback and Core-side ontology extraction capped at `45s` when `ontology_triples` is omitted), `GET /internal/v1/projects/{project_id}/intel` (enriched with datasets, documents, semantic metrics, active pack, and deployment mode), `POST /internal/v1/llm/chat` (zero-trust Core LLM Gateway — decrypts provider keys and enforces SSRF strictly inside Core when Harness runs with `LLM_GATEWAY_MODE=core`), `POST /internal/v1/auth/refresh`, `POST /internal/v1/auth/reissue` (service-token-guarded delegated reissue for expired tokens after crash/`XAUTOCLAIM`, `<= 24h` age + active run check), `POST /internal/v1/approvals`, `GET /internal/v1/approvals/{approval_id}`, and `POST /internal/v1/audit/events` — plus `GET /internal/v1/plugins/{plugin_id}/bundles/{bundle_sha256}` in `internal_plugins.py`.
- **Standalone Harness (`vernier-harness`)**: Runs from slim `Dockerfile.harness` (no DuckDB/Pandera/PyArrow, no `OMNI_BI_MASTER_KEY`, no `INTERNAL_JWT_SECRET`, no S3 credentials). By default in `compose.yaml` and Helm, `LLM_GATEWAY_MODE=core` routes all Harness model completions through Core `POST /internal/v1/llm/chat` (no LLM API keys needed in Harness; `direct` is test-only). Set both `INTERNAL_JWT_SECRET` and `INTERNAL_SERVICE_TOKEN` (`>= 32` chars) in `.env` before running `docker compose up -d --build`. Operational limits (`max_steps`, `max_tool_calls`, `max_tokens_per_run`, `wall_clock_seconds`, `llm_timeout_seconds`, `sandbox_timeout_seconds`, `allow_user_model_override`) are read live from DB `runtime_settings` via **Settings → Limits & Budgets** and hot-reloaded on Redis Pub/Sub (`vernier:control:settings:updated`) plus a `30s` safety poll with zero restarts.
- **Zero-trust scoping**: `project_id`, `sub`, `role`, and `capabilities` are always derived from the verified JWT—never from request bodies—and `web_enabled` is recomputed server-side.

### Troubleshooting

| Symptom | Fix |
| :--- | :--- |
| `{"detail":"Not Found"}` at `/` | Build the UI (`cd web && npm run build`) or run via `docker compose up -d --build`. |
| `/readyz` returns `503` (`worker: stale/missing`) | Start `vernier-worker` (`docker compose up -d vernier-worker` or `uv run omni-bi worker`). |
| `401` on API calls | Set your `OMNI_API_KEY` under **Settings (`⋮`)** or sign in via `POST /v1/auth/login` / OIDC. |
| `403 insufficient role` | The current role lacks permission (`viewer` → `analyst` → `approver` → `admin`). |
| OpenRouter + local Ollama embeddings | Keep `LLM_PROVIDER=openrouter` and set `EMBEDDING_BASE_URL=http://localhost:11434/v1`, `EMBEDDING_MODEL=nomic-embed-text`, `EMBEDDING_DIM=768`. |
| `webhook` / `trigger_workflow` / `notify` unavailable | Set `WEBHOOK_URL`, `WORKFLOW_WEBHOOK_URL`, or `APPRISE_URLS` in `.env` and restart. |
| `docker compose` can't reach host Ollama | Keep `EMBEDDING_BASE_URL` / `LLM_BASE_URL` for local runs, and set `DOCKER_EMBEDDING_BASE_URL=http://host.docker.internal:11434/v1` in `.env` (`compose.yaml` already maps `host.docker.internal:host-gateway`). For chat on host Ollama, set `LLM_BASE_URL=http://host.docker.internal:11434/v1`. |
| `llm_error: NotFoundError (HTTP 404)` with `openrouter/free` | `openrouter/free` rotates across ephemeral free backends that can fail mid-run or loop tools. `vernier-harness` retries transient upstream `404`s (up to 2 times), strips unsupported `temperature`, and surfaces provider `metadata.raw`; configure a pinned reliable tool-calling model in **Settings → Models & Providers** (or `LLM_MODEL` / `config/llm.yaml`). |
| `vernier-worker` marked `unhealthy` despite active runs | Older Compose healthchecks imported `omni_bi.store.postgres_base` and exceeded `5s`; current `compose.yaml` uses a lightweight stdlib + `asyncpg` check (`timeout: 10s`). Pull/recreate `vernier-worker` if using an older file. |
| Ontology stays empty in remote mode | Check `docker logs vernier-api` for `ontology triple extraction failed` or `timed out` warnings (`POST /internal/v1/runs/{run_id}/commit` runs Core-side extraction with a `45s` bound when `ontology_triples` is omitted). Note existing completed runs are not backfilled automatically. |

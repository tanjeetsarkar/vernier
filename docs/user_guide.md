# Vernier User Guide

**Vernier** is a self-hosted, local-first visual intelligence workbench. Drop data files, paste URLs or RSS feeds, or ask a plain-English question — Vernier acquires and organizes the evidence, runs read-only SQL and search, renders charts or structured briefs, and asks your approval before taking any external action.

> **Keeping this guide current.** Screenshots live in `docs/images/` and are produced by `web/e2e/guide.shots.ts` (`cd web && npm run build && npm run screenshots`). `tests/unit/test_docs.py` verifies every link, setting, plugin, CLI command, step kind, and step status; see [developer_guide.md §14](developer_guide.md#14-keeping-the-guides-in-sync).

## Contents
1. [Quick start](#1-quick-start)
2. [Navigate Vernier](#2-navigate-vernier)
3. [Add data](#3-add-data)
4. [Ask and verify](#4-ask-and-verify)
5. [Act, watch, and decide](#5-act-watch-and-decide)
6. [Privacy, web search, and auth](#6-privacy-web-search-and-auth)
7. [Docker and operations](#7-docker-and-operations)
8. [Reference](#8-reference)

---

## 1. Quick start

### Option A — Docker Compose (recommended)
Runs database migrations, the isolated background worker (`vernier-worker`), and the API + UI (`vernier-api`) with zero local Python or Node setup:

```bash
cp .env.example .env                    # set LLM_* values (or keep local Ollama)
docker compose up -d --build            # open http://127.0.0.1:8000
```

Enable optional services with Compose profiles:

```bash
docker compose --profile search up -d                        # SearXNG web search
docker compose --profile docs up -d                          # Docling Serve PDF/DOCX parser
docker compose --profile actions up -d                       # n8n workflow automation (:5678)
docker compose --profile team up -d                          # PostgreSQL + pgvector
docker compose --profile search --profile docs --profile actions up -d
```

### Option B — Local (`uv`)
Requires Python 3.12+, [uv](https://docs.astral.sh/uv/), and Node 20+ (to build the UI):

```bash
cp .env.example .env
ollama pull qwen2.5:3b && ollama pull nomic-embed-text
uv sync
(cd web && npm install && npm run build)
uv run omni-bi serve                    # http://127.0.0.1:8000
```

In a second terminal, run the background worker if you use async syncs (`/v1/pipelines/*/sync`), DLQ replay, or recurring watches:

```bash
uv run omni-bi worker
```

### Use OpenRouter
Replace the Ollama values in `.env` and restart Vernier:

```dotenv
LLM_PROVIDER=openrouter
LLM_API_KEY=<your OpenRouter API key>
LLM_MODEL=openai/gpt-4.1-mini
EMBEDDING_MODEL=openai/text-embedding-3-small
EMBEDDING_DIM=1536
```

Match `EMBEDDING_DIM` to your embedding model. If you change embedding models, point `OMNI_DATA_DIR` to a fresh directory and re-ingest.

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

![AskSurface idle omnibox](images/workbench-empty.png)

The header has **strictly 3 destinations**, a project switcher, `+ New`, and a Settings menu (`⋮`):

| Area | Purpose |
| :--- | :--- |
| **`Workspace`** *(default)* | Ask questions, drop files, paste URLs/RSS, inspect auto-generated visuals, and verify SQL/citations. |
| **`Data`** | Manage datasets, documents, URLs/feeds, Medallion sync health, DLQ quarantine replay, and **Metrics & Rules**. |
| **`Actions`** | Approve pending HITL actions, manage recurring **Watches**, audit **Decisions & check-ins**, and view action channels. |
| **Settings menu (`⋮`)** | Rename project, toggle **Include Global Knowledge**, opt in to public web search, switch **Light / Dark** theme, open **System Learning**, open **Evidence Graph**, or enter an optional `OMNI_API_KEY`. |

![Vernier header bar](images/workspace-bar.png)

- **Projects** isolate sources, threads, and decisions. Your first upload or question auto-names an untitled project; rename it to lock the name.
- **On phones (`< 768px`)**, a 3-tab bottom bar mirrors `Workspace`, `Data`, and `Actions`. Visuals stay on top, and the thread opens in a slide-up drawer.

![Mobile Workspace with 3-tab bottom bar](images/mobile-canvas.png)

---

## 3. Add data

Add sources directly inside **`Workspace`** (drop or attach files, or paste a URL/RSS link into the omnibox with inline progress — no tab switching) or manage them in **`Data`**.

![DataHub sources and schema view](images/sources-panel.png)

| Input | Handling |
| :--- | :--- |
| `.csv`, `.tsv`, `.parquet`, `.json`, `.jsonl` | Validated through the Medallion Bronze → Silver Parquet pipeline (`local_dataset`); malformed rows go to DLQ instead of failing the whole import. |
| `.pdf`, `.docx`, `.pptx`, `.html` | Stored raw (Bronze) and parsed via `docling_parser` (`DOCLING_URL` when configured; falls back locally to `pypdf` for PDF and XML extraction for DOCX). |
| `.xml`, `.rss`, `.atom` or page URLs | Deduplicated and indexed for keyword + vector search (`rss_news`, `web_url`) with `ETag`/`Last-Modified` state and provenance. |

### Auto-digest & starter chips
As soon as data lands, `Workspace` shows a compact digest card, headline KPI strip, and up to **3 starter chips**.

![Auto-digest card and starter chips](images/auto-digest-home.png)

### Metrics & Rules
Open **`Data → Metrics & Rules`** to define endorsed metrics (`SUM(revenue)`), glossary terms, and trusted SQL queries. Endorsed entries guide future answers; projects with **Include Global Knowledge** enabled also inherit endorsed global glossary terms.

### Pipeline health & DLQ replay
Each dataset in **`Data`** shows its latest Medallion stage (`ready`, `degraded`, `failed`) with a **Sync** button. If any rows were quarantined, the **DLQ Quarantine** panel lets admins replay them after fixing the schema or source.

---

## 4. Ask and verify

Submitting a question, URL, or file transitions smoothly from the centered omnibox to the split workbench:

- **Left `AnalysisRail` (collapsible):** compact live status pill, step timeline, concise cited summary, inline approval card, and follow-up box (supports drag-and-drop).
- **Right `InsightStage`:** segmented switch for **`Insights`** (mandatory visuals), **`Evidence Graph`**, and **`Data`** (read-only table preview backed by Silver Parquet).

![WorkspaceSplit completed run with chart](images/run-completed.png)

Every completed run is guaranteed to emit at least one visual (`view_created` before `run_completed`). If the model doesn't call `create_view`, Vernier deterministically synthesizes a `kpi_strip`, `chart`, `table`, or `brief`.

### Citations & Trust Drawer
- Click any numbered pill (`[1]`, `[2]`) to see the exact retrieved SQL rows or document excerpt.
- Click **`Verify sources & SQL`** (or **`Verify`** in the stage header) to open the slide-over drawer with executed read-only SQL (**Copy**), row coverage, applied filters, passages, and caveats (`partial_coverage`, `stale_source`, `low_confidence`, `source_blocked`, `unverified_claim`).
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
| `graph` | Interactive node-link graph (`Ego view` on phones). |
| `ego_explorer` | One entity and its grouped one-hop connections. |
| `brief` | Structured cited Markdown summary. |

### Evidence Graph
Open **`Evidence Graph`** in `InsightStage` (or from the Settings menu before starting a run) to link typed entities, resolve duplicates without losing conflicting statements (*contested* markers), run public transforms, pin nodes across layouts (`Layered`, `Radial`, `Grouped`, `Stress`), and attach manual clips to paywalled/blocked cards.

![Evidence Graph investigation board](images/investigation-board.png)

---

## 5. Act, watch, and decide

- **Approvals (HITL):** Side-effecting actions (`export_report`, `webhook`, `trigger_workflow`, `notify`) always pause for approval bound to the SHA-256 digest of their exact JSON arguments. Approve or reject inline in **`Workspace`** or inside **`Actions`**.
- **Workflow & Notification Channels:** Set `WORKFLOW_WEBHOOK_URL` (+ optional `WORKFLOW_WEBHOOK_SECRET` for HMAC-SHA256 `X-Vernier-Signature`) to trigger **n8n** / **Windmill**, or `APPRISE_URLS` to notify Slack, Teams, Discord, Telegram, Email, or PagerDuty.
- **Recurring Watches:** In **`Actions`**, attach a cron schedule to any endorsed SQL query. The worker re-evaluates it on schedule and after linked `pipeline_sync` refreshes, highlighting metric changes inside **`Decision check-in`** without overwriting human review notes.
- **Decisions Log:** Filter recorded recommendations by confidence (`low`, `medium`, `high`), inspect linked evidence and views, and record outcome check-ins (**Pending**, **Confirmed**, **Partial**, **Wrong**).
- **System Learning:** Open from **`Settings → System Learning`** or **`Data → Metrics & Rules`** to review suggested SQL patterns, judgment rules (with optional **Promote to Global** and **Rollback**), source reliability, and reusable playbooks.

![Decisions log with linked evidence](images/decisions-log.png)
![System Learning drawer](images/learning-drawer.png)

---

## 6. Privacy, web search, and auth

- **Opt-in web search:** Disabled by default. Requires both a configured provider (`WEB_SEARCH_PROVIDER`) and toggling **Allow public web search** in the Settings menu. Queries are minimized (dataset names, column names, URLs, emails, IPs, and secret-like tokens are stripped). When coverage is `MISSING` or `PARTIAL`, Vernier fetches 3–5 public pages, stores raw Bronze blobs, indexes Silver documents, and extracts quantitative tables into `web_extracted_<run_id>`.
- **Blocked sources:** Respects `robots.txt` and rate limits; paywalls, logins, and challenges are recorded without bypassing. Supply permitted HTML/PDF/image copies via the Evidence Graph card or `POST /v1/projects/{id}/manual-clip`.
- **Read-only SQL & timeout:** Queries are restricted to `SELECT`/`WITH`, capped at `SQL_ROW_LIMIT`, and executed in isolated read-only DuckDB connections. Runs enforce `DEFAULT_TIMEOUT_SECONDS` (active time) and can be cancelled anytime.
- **Auth modes (`OMNI_BI_AUTH_MODE`):**
  - `local` *(default)*: open on localhost when `OMNI_ADMIN_PASSWORD_HASH` is unset and `OMNI_AUTH_REQUIRED=false`; enforces Argon2 login + signed session cookie once configured (or `OMNI_API_KEY` for programmatic access).
  - `forward_auth`: trusts `Remote-User` / `Remote-Email` / `Remote-Groups` from **Authelia**, **Authentik**, or **Caddy** (restricted to `OMNI_TRUSTED_PROXY_IPS` when set).
  - `oidc`: Authorization Code + PKCE (`S256`) login with JWKS verification for **Pocket ID** or **Keycloak**.
- **Project RBAC:** Hierarchical roles — `viewer` (read) → `analyst` (ingest, run, semantic, watches) → `approver` (approve actions, review adaptations, outcomes) → `admin` (workspace settings, DLQ replay, secrets, memberships).
- **Encrypted secrets:** Connector credentials and admin secret overrides are encrypted at rest with Fernet (`OMNI_BI_MASTER_KEY`).

---

## 7. Docker and operations

The default Compose stack runs `migrate` (`alembic upgrade head`) → `vernier-worker` → `vernier-api`, sharing the `vernier_data` volume at `/data`.

```bash
# Start, inspect, and tail logs
docker compose up -d --build
docker compose ps
docker compose logs -f vernier-api vernier-worker

# Health probes (unauthenticated)
curl -fsS http://127.0.0.1:8000/healthz      # liveness
curl -fsS http://127.0.0.1:8000/readyz       # DB + worker heartbeat (+ optional LLM check)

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

## 8. Reference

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
| `export_report` | action | Writes a Markdown/HTML brief to `data/exports/`. | **yes** |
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
All settings load from environment variables or `.env` (see `.env.example` for a ready template).

| Setting | Default | Purpose |
| :--- | :--- | :--- |
| `OMNI_DATA_DIR` | `data` | Data directory (`/data` in Docker). |
| `OMNI_API_KEY` | *(unset)* | Optional static key required in `X-API-Key`. |
| `OMNI_HOST` / `OMNI_PORT` | `127.0.0.1` / `8000` | Bind host and port for `serve`. |
| `LLM_PROVIDER` | `openai` | `openai`, `openrouter`, or `mock`. |
| `LLM_BASE_URL` / `LLM_API_KEY` / `LLM_MODEL` | Ollama / `ollama` / `qwen2.5:3b` | Chat endpoint, key, and tool-capable model. |
| `LLM_TIMEOUT_SECONDS` | `120` | Per-call model timeout. |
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

# Vernier (Omni-BI) — Hybrid BI & Agentic Intelligence Platform

**Vernier** (`omni-bi`) is a self-hosted **Visual Intelligence & Hybrid BI** platform that combines unstructured intelligence (web pages, news, RSS, PDFs) with structured analytics (CSV, Parquet, JSON, APIs, databases) inside a bounded, auditable LLM research harness.

Vernier **v2.0** runs as a modular, Kubernetes-ready distributed stack — **`vernier-api`** (Core API, data plane, security, UI), **`vernier-harness`** (standalone 7-pillar checkpointed agent runtime with Hermes-style bounded memory and self-learning Reflector), **`vernier-sandbox`** (zero-secret warm pool for Tier B plugin scripts/hooks), and **`vernier-worker`** (`pipeline_sync`, `dlq_replay`, `watch_eval`, and `bulk_ingest` batches) — backed by **PostgreSQL 17 (`pgvector`)**, **S3/MinIO**, and **Redis** (Streams + Pub/Sub). `SQLiteStore`, `LocalBlobStore`, and in-memory `EventBus` remain available strictly as opt-in offline test adapters.

It ships with **Research Packs & a Multi-Facet Planner**, **Living Multi-Block Reports** with smart in-place block matching and Markdown/HTML export, a **Typed Domain Ontology** with a concentric radial explorer and cross-project bridging, a **3-Tier Fixed-Budget Context Manager**, **Runtime Claude Code & `agentskills.io` Plugins** with zero-restart hot-reload, **Bulk Batch Orchestration**, a **Unified Skills Catalog**, **Modular `config/*.yaml` Configuration** with `omni-bi init` / `omni-bi doctor`, and human-in-the-loop (HITL) approval gates for every external action.

## What it does

1. **Ingest & Organize.** Validate CSV, Parquet, JSON, and `dlt` connector syncs through a Medallion Bronze → Silver Parquet pipeline (with Pandera checks and DLQ replay). Parse PDF/Office files via Docling Serve (with local `pypdf`/DOCX fallback), index RSS/web sources with `ETag`/`Last-Modified`, and respect publisher `robots.txt`/paywall limits with manual clip support.
2. **Plan & Route.** Check local project knowledge first, pick a matching **Research Pack** (`General Intelligence`, `Medicine & Healthcare`, `Software & SaaS`, `Companies & Markets`, or custom), plan 4–6 orthogonal angles, and fetch missing public web evidence in parallel (semaphore-bounded, opt-in).
3. **Investigate & Remember.** Run read-only DuckDB SQL, hybrid FTS5 + vector document search, and allowlisted read-only MCP tools. A **3-tier context manager** enforces fixed token budgets (`<= 700` project state persisting across threads, `<= 500` rolling thread memory compressed every 4th turn, dynamic turn evidence).
4. **Living Report & Ontology.** Turn 1 builds a coordinated multi-block **Living Report** (`executive_summary`, `kpi_strip`, `comparison_matrix`, `chart`, `pros_cons`, `narrative_section`, `ontology_snapshot`); follow-up turns apply incremental patches (`v1 → v2`) with `Updated in vN` badges, version history, and one-click Markdown/HTML export. Explore typed entities and labeled relationships in the focal radial **Ontology Explorer** (capped at 25 nodes, `Cross-Topic` bridging, verbatim quotes, and **"Research deeper"**).
5. **Decide, Act & Extend.** Record decisions with provenance, attach recurring SQL **Watches**, review learned rules in **System Learning**, and gate every side-effecting action (`export_report`, `webhook`, `trigger_workflow` for n8n/Windmill, `notify` via Apprise) behind explicit HITL approvals. Manage packs, connectors, MCP servers, and actions from the **Extensions Catalog** plug icon.

## Quickstart

### Option A — Docker Compose (recommended)

```bash
uv run omni-bi init                     # interactive wizard -> minimal .env (0600) + config/*.yaml
docker compose up -d --build            # postgres, redis, minio -> migrate -> worker -> api -> sandbox -> harness
docker compose exec vernier-api omni-bi doctor

# Optional service profiles:
docker compose --profile search up -d   # SearXNG web search
docker compose --profile docs up -d     # Docling Serve PDF/DOCX parser
docker compose --profile actions up -d  # n8n workflow automation (:5678)
```

`compose.yaml` mounts `./config:/config:ro` (`OMNI_CONFIG_DIR=/config`), so edits to `config/*.yaml` and `config/prompts/planner.yaml` apply on container restart without rebuilding the image.

### Option B — Local (`uv`)

Requirements: Python 3.12+ with [uv](https://docs.astral.sh/uv/), Node 20+ (to build the UI), and an OpenAI-compatible model (local [Ollama](https://ollama.com) by default, or OpenRouter / OpenAI).

```bash
uv run omni-bi init                       # generates 5-var bootstrap .env + config/*.yaml
ollama pull qwen2.5:3b && ollama pull nomic-embed-text
uv sync
(cd web && npm install && npm run build)  # FastAPI serves web/dist
uv run omni-bi doctor                     # verify config, Fernet key, DB, worker, LLM, security
uv run omni-bi serve                      # http://127.0.0.1:8000 (API docs at /docs)
# Optional second terminal for async syncs, DLQ replay, and watches:
uv run omni-bi worker
```

### Demo mode (no model required)

```bash
uv run omni-bi ingest local_dataset --params '{"path": "tests/fixtures/sample_sales.csv"}'
uv run omni-bi ingest rss_news      --params '{"path": "tests/fixtures/sample_news.xml"}'
LLM_PROVIDER=mock OMNI_MOCK_SCRIPT=tests/fixtures/mock_script_northeast.json OMNI_MOCK_DELAY_MS=400 \
  uv run omni-bi serve
# Ask: "Why did Q3 revenue dip in the Northeast region, visualize the monthly trend,
#       and recommend whether to shift supplier allocation?"
```

UI development: `cd web && npm run dev` (proxies `/v1` and `/healthz` to `OMNI_API_URL`, default `http://127.0.0.1:8000`).  
Other CLI commands: `omni-bi init`, `omni-bi doctor`, `omni-bi plugins`, `omni-bi schema`, `omni-bi semantic export/import`, `omni-bi backup`, `omni-bi restore`, `omni-bi worker`, `omni-bi version`.

### Service integrations

See [docs/guides/user_guide.md §7](docs/guides/user_guide.md#7-integrate-external-services) for copy-pasteable setup recipes:
- **n8n & Windmill:** HMAC-SHA256 signed webhooks (`WORKFLOW_WEBHOOK_URL`, `WORKFLOW_WEBHOOK_SECRET`, `X-Vernier-Signature: sha256=<hex>`, `WORKFLOW_ALLOW_PRIVATE_HOSTS=true` for localhost/Docker).
- **Apprise notifications:** Slack, Discord, Telegram, Teams, Email, PagerDuty via `APPRISE_URLS`.
- **MCP tool servers:** Streamable HTTP JSON-RPC (`MCP_ENABLED=true`, `MCP_SERVERS_JSON`), testable directly in **Extensions → External Tools (MCP)** (`readOnlyHint`/`destructiveHint` enforced).
- **Claude Code & `agentskills.io` runtime skills (v2.0):** Install, approve, roll back, and hot-reload plugins with zero restarts via `/v1/plugins/install` and `/v1/skills*`, isolating Tier B scripts/hooks inside the zero-secret `vernier-sandbox` pool, plus `POST /v1/batches` (`bulk_research` / `bulk_ingest`) and the Hermes Reflector — see [docs/guides/user_guide.md §6](docs/guides/user_guide.md#install-and-enable-claude-code-or-agentskillsio-skills).
- **`dlt` connectors:** Incremental `rest_api`, `github`, `stripe`, `sql_database`, and `filesystem` ingestion into Silver Parquet.
- **Docling Serve & Web Search:** Optional `DOCLING_URL` for layout-aware PDF/Office parsing, and opt-in `WEB_SEARCH_PROVIDER` (`searxng`, `tavily`, `exa`) with minimized public queries.
- **Auth & secrets:** `local` (Argon2 + cookie or `OMNI_API_KEY`), `forward_auth`, or `oidc` (PKCE + JWKS), hierarchical project RBAC, and Fernet-encrypted secrets (`OMNI_BI_MASTER_KEY`).

## Checks

```bash
uv run ruff check . && uv run ruff format --check . && uv run pyright && uv run pytest -m 'not live'
uv run pytest -m live                 # optional: configure a real model provider first
cd web && npx playwright install chromium
npm run typecheck && npm run lint && npm test && npm run build && npm run e2e && npm run e2e:mobile && npm run e2e:board
```

`pytest` also runs `tests/unit/test_docs.py` to enforce sync between links, section anchors, events, routes, settings, plugins, CLI commands, module maps, npm scripts, and screenshots. After UI changes, refresh guide screenshots with `cd web && npm run build && npm run screenshots`. Enable the guide-sync commit hook once per clone with `git config core.hooksPath .githooks`.

## Documentation

- [docs/README.md](docs/README.md): **categorized documentation portal** (Guides, Operations, Architecture, Specs, Archive).
- [docs/guides/user_guide.md](docs/guides/user_guide.md): **start here as a user.** Starter Briefs, Living Briefs, Connections graph, Playbooks & Packs builders, Fact-Check Export, Settings, integrations, and screenshots.
- [docs/guides/cli_guide.md](docs/guides/cli_guide.md): **unified Python CLI (`vernier` / `omni-bi`)** for Docker Compose, `kind`/Helm/Kubernetes, cloud GKE deploys, `--dry-run`, backup, smoke testing, and clean teardown.
- [docs/operations/kubernetes_local_and_prod_guide.md](docs/operations/kubernetes_local_and_prod_guide.md): local `kind`, Helm v4, debugging, GCP GKE deployment, and complete stop/wipe/teardown guides.
- [docs/guides/developer_guide.md](docs/guides/developer_guide.md): **start here as a developer.** Setup, codebase map, plugins, testing, and guide sync.
- [agents.md](agents.md): operating manual, simplicity guardrails, repo layout, and verification commands for coding agents.
- [docs/architecture/v2_architecture.md](docs/architecture/v2_architecture.md): as-built v2.0/v2.1 distributed architecture.
- [docs/architecture/architecture.md](docs/architecture/architecture.md): original v1 behavioral loop and evolution path.
- [docs/architecture/core_schemas_and_plugins_spec.md](docs/architecture/core_schemas_and_plugins_spec.md): canonical models, DDL, plugin protocols, and as-built SSE/REST contracts.
- [docs/architecture/technical_glossary_and_decisions.md](docs/architecture/technical_glossary_and_decisions.md): technical decisions and upgrade triggers.
- [docs/specs/v2_1/vernier_v2_1_product_and_architecture_spec.md](docs/specs/v2_1/vernier_v2_1_product_and_architecture_spec.md): v2.1 product & architecture spec.
- [docs/specs/v2_1/vernier_v2_1_implementation_plan_and_contracts.md](docs/specs/v2_1/vernier_v2_1_implementation_plan_and_contracts.md): v2.1 engineering contracts and phased roadmap.
- [docs/archive/README.md](docs/archive/README.md): historical v0.2–v1.2 specs, roadmaps, and agent playbooks.

# README.md — Omni-BI (Simplified Hybrid Business Intelligence)

`omni-bi` is a local-first, modular **Hybrid Business Intelligence** platform that combines unstructured intelligence (news, websites, articles) with structured analytics (CSV, Parquet, JSON datasets) inside a bounded, auditable LLM research harness.

Vernier v0.3 runs on a single Python process with embedded SQLite and DuckDB, five plugin protocols, declarative visualizations, and approval gates for external actions. Projects organize work and share sources by reference. The Investigation Board connects evidence and shows contradictions, and the Learning Drawer makes learned SQL advice, source reliability, judgment rules, and playbooks reviewable and reversible.

## What it does

1. **Ingest** CSV, Parquet, or JSON datasets (DuckDB), plus news feeds, web pages, and uploads (SQLite with FTS5 and vector search), all with provenance.
2. **Route.** For each question, the app decides *where to look*: datasets, documents, the public web (opt-in), or MCP tools (opt-in). It explains each choice and each skipped source.
3. **Investigate** with a bounded LLM harness using read-only SQL, hybrid document search, and web fetch. Every step streams live to the UI.
4. **Visualize** with charts, tables, graphs, and cited briefs, rendered from declarative `ViewSpec`s.
5. **Decide & act.** Decisions are recorded with their evidence. Side-effecting actions (export, webhook) pause for your approval.

Public collection respects publisher restrictions. If a source is blocked, use an independent public source or attach an HTML, PDF, or image clip that you are permitted to provide. Chromium rendering and hosted services are optional.

## Quickstart

Requirements: Python 3.12+ with [uv](https://docs.astral.sh/uv/), Node 20+ (only to build the UI), and an OpenAI-compatible model. The default is local [Ollama](https://ollama.com).

```bash
cp .env.example .env                    # model, safety timeout, optional web search / MCP
ollama pull qwen2.5:3b && ollama pull nomic-embed-text
uv sync
(cd web && npm install && npm run build)  # FastAPI serves web/dist
uv run omni-bi serve                      # http://localhost:8000 (API docs at /docs)
```

Try it without a model by using the deterministic scripted LLM:

```bash
uv run omni-bi ingest local_dataset --params '{"path": "tests/fixtures/sample_sales.csv"}'
uv run omni-bi ingest rss_news --params '{"path": "tests/fixtures/sample_news.xml"}'
LLM_PROVIDER=mock OMNI_MOCK_SCRIPT=tests/fixtures/mock_script_northeast.json OMNI_MOCK_DELAY_MS=400 \
  uv run omni-bi serve
# Ask: "Why did Q3 revenue dip in the Northeast region, visualize the monthly trend,
#       and recommend whether to shift supplier allocation?"
```

Other CLI commands:
- `uv run omni-bi plugins` lists every plugin, whether it is available, and why not.
- `uv run omni-bi schema` exports the OpenAPI document.

UI development: `cd web && npm run dev`. Vite proxies `/v1` to `OMNI_API_URL`, which defaults to `http://127.0.0.1:8000`.

### Optional integrations
- **Public web search:**
  1. Set `WEB_SEARCH_PROVIDER=searxng` and `WEB_SEARCH_URL`.
  2. Enable the "Web search" toggle in the UI (or `PUT /v1/workspace/settings`).
  Only a minimized query (with workspace identifiers removed) is sent, and skips are shown in the timeline.
- **MCP bridge:** set `MCP_ENABLED=true` and add allowlisted servers to `MCP_SERVERS_JSON`. Only read-only tools are registered, as `mcp_<server>_<tool>`.
- **API key:** set `OMNI_API_KEY` when exposing the server beyond localhost. Enter the key in the UI's top bar.

## Checks

```bash
uv run ruff check . && uv run ruff format --check . && uv run pyright && uv run pytest -m 'not live'
uv run pytest -m live                 # optional: configure a real model provider first
cd web && npx playwright install chromium
npm run lint && npm test && npm run build && npm run e2e && npm run e2e:mobile && npm run e2e:board
```

`pytest` also checks the documentation (`tests/unit/test_docs.py`): links must resolve; every event type, setting, and API route must be documented; and the user/developer guides must cover every setting, plugin, CLI command, module, and screenshot (their code examples are executed). After UI changes, refresh the guide screenshots with `cd web && npm run build && npm run screenshots`. Enable the guide-sync commit hook once per clone with `git config core.hooksPath .githooks`.

## Documentation

- [docs/user_guide.md](docs/user_guide.md): **start here as a user.** Illustrated walkthrough of the workbench, live activity timeline, approvals, decisions, configuration, and troubleshooting.
- [docs/developer_guide.md](docs/developer_guide.md): **start here as a developer.** Setup, codebase map, how a question flows, writing plugins, testing, and keeping the guides in sync.
- [agents.md](agents.md): operating manual, v1 guardrails, repo layout, and verification commands for coding agents.
- [docs/architecture.md](docs/architecture.md): the 5-stage BI loop, module boundaries, source routing, the live activity timeline, and the API.
- [docs/technical_glossary_and_decisions.md](docs/technical_glossary_and_decisions.md): every concept in v1 vs. future state, with upgrade triggers.
- [docs/core_schemas_and_plugins_spec.md](docs/core_schemas_and_plugins_spec.md): models, DDL, plugin protocols, and the harness/SSE contract. §6 lists as-built additions.
- [docs/implementation_roadmap.md](docs/implementation_roadmap.md): milestones M0–M5, with status and the tests that verify each.
- [docs/v0_3_implementation_roadmap.md](docs/v0_3_implementation_roadmap.md): v0.3 milestones M11–M16 and the offline release scenario.

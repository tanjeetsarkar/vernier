# README.md — Omni-BI (Simplified Hybrid Business Intelligence)

`omni-bi` is a local-first, modular **Hybrid Business Intelligence** platform that combines unstructured intelligence (news, websites, articles) with structured analytics (CSV, Parquet, JSON datasets) inside a bounded, auditable LLM research harness.

It replaces the multi-language, multi-broker complexity of `omni-g` and the multi-tenant enterprise overhead of `haas` with a single-process Python core, embedded SQLite + DuckDB storage, a 4-protocol plugin system, declarative visualizations, and Human-in-the-Loop (HITL) decision gates.

## Documentation Pack (Start Here for Humans & Coding Agents)

- **`AGENTS.md`**: Operating manual, strict v1 simplicity guardrails, repo layout, and verification commands for coding agents.
- **`ARCHITECTURE.md`**: The 5-stage Hybrid BI behavioral loop, module boundaries, API surface, security model, and 3-stage scaling path.
- **`TECHNICAL_GLOSSARY_AND_DECISIONS.md`**: Plain-English definitions of every technical concept with **Current Proposed State (v1)** vs. **Future State (v2/v3)** and concrete upgrade triggers.
- **`CORE_SCHEMAS_AND_PLUGINS_SPEC.md`**: Authoritative Pydantic v2 models, SQLite DDL, DuckDB read-only rules, the 4 Plugin Protocols (`Ingestor`, `Tool`, `Visualizer`, `Action`), and the Harness/SSE contract.
- **`IMPLEMENTATION_ROADMAP.md`**: Step-by-step milestones (M0–M5) with file targets and acceptance tests.

## Quickstart Target (Once Built via M0–M4)

```bash
# 1. Configure your OpenAI-compatible LLM (Ollama or cloud)
cp .env.example .env

# 2. Install dependencies and start the unified app (zero Docker required)
uv sync
uv run omni-bi serve
```

Open `http://localhost:8000` to ingest sources, run bounded research threads, explore dynamically rendered charts/graphs/tables, and approve real-world actions.

## How to Build This With a Coding Agent

1. Initialize a new git repository and copy all five Markdown files into the repo (keep `AGENTS.md` and `README.md` at the repo root, and place the other three inside `docs/`).
2. Instruct your coding agent:
   > *"Read `AGENTS.md` and the specs in `docs/`. Implement Milestone 0 and Milestone 1 from `docs/IMPLEMENTATION_ROADMAP.md`, run ruff, pyright, and pytest, and report results before moving to Milestone 2."*
3. Review each milestone's tests before advancing so the codebase stays small, modular, and strictly aligned with v1 guardrails.

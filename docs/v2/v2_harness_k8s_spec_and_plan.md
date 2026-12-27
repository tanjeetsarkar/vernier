# Vernier v2.0 — Engineering Specification & Implementation Plan

> **Audience**: Engineering team and autonomous coding agents (Helium, Hydrogen, or equivalent). Every module boundary, database table, wire contract, security invariant, and acceptance test is specified so implementation can proceed phase-by-phase without guesswork or breaking v1.2 functionality.

---

## 1. Repository & Package Layout

Keep a **single monorepo** with clean package boundaries so Docker builds, Helm charts, shared Pydantic contracts, and integration tests stay in lockstep:

```text
vernier/
├── charts/vernier/                  # Umbrella Helm chart (local kind/k3d + prod values)
│   ├── Chart.yaml
│   ├── values.yaml                  # Base defaults
│   ├── values-local.yaml            # Local kind/k3d overrides (MinIO, PG, Redis, 1 replica)
│   ├── values-prod.yaml             # Prod HA overrides (HPA, PDB, TLS, gVisor, external DB/S3)
│   └── templates/
├── src/
│   ├── omni_bi/                     # vernier-core (existing API, data plane, security, UI host)
│   │   ├── store/
│   │   │   ├── postgres_store.py    # NEW: MetadataStore over asyncpg + pgvector
│   │   │   ├── s3_blob_store.py     # NEW: BlobStore over S3 / MinIO
│   │   │   └── redis_bus.py         # NEW: Distributed EventBus + PubSub over Redis Streams/PubSub
│   │   ├── plugins/
│   │   │   ├── bundle_importer.py   # NEW: Claude Code / agentskills.io importer + Tier A/B/C scanner
│   │   │   └── skill_models.py      # NEW: Unified Skill/Plugin Pydantic contracts
│   │   └── api/routes/
│   │       ├── internal_rpc.py      # NEW: mTLS/JWT internal tool & data gateway for Harness
│   │       └── skills.py            # NEW: /v1/plugins/install, /v1/skills, hot-reload triggers
│   ├── vernier_contracts/           # NEW: Shared Pydantic v2 schemas (Core <-> Harness <-> Sandbox)
│   │   ├── principal.py             # Signed PrincipalContext JWT claims
│   │   ├── jobs.py                  # RunJob, BatchJob, SubJob, CheckpointState
│   │   ├── rpc.py                   # InternalToolRequest, InternalToolResponse
│   │   ├── skills.py                # PluginManifest, SkillSpec, SkillVersion, TrustTier
│   │   └── sandbox.py               # SandboxExecRequest, SandboxExecResponse
│   ├── vernier_harness/             # NEW: Standalone 7-pillar Harness service
│   │   ├── app.py                   # Health/readiness + Redis Streams consumer lifecycle
│   │   ├── loop.py                  # Pillar 1: Checkpointed state-machine agent loop
│   │   ├── context.py               # Pillar 2: Frozen-prefix 6-slot ContextManager
│   │   ├── tools.py                 # Pillar 3: ToolRouter + Core RPC client + Claude Code Alias Mapper
│   │   ├── skills_runtime.py        # Hot-reloading L0-L2 SkillRegistryCache + ${CLAUDE_PLUGIN_ROOT}
│   │   ├── memory.py                # Pillar 4: Hermes-style bounded memory + episodic recall
│   │   ├── permission.py            # Pillar 5: Zero-trust ALLOW / ASK / DENY PermissionGate
│   │   ├── verifier.py              # Pillar 6: Pre-commit citation, schema, visual & numeric verifier
│   │   ├── reflector.py             # Pillar 7: Hermes-style SKILL.md drafting Reflector
│   │   └── orchestrator.py          # Redis Streams consumer group, XAUTOCLAIM leases, bulk fan-out/fan-in
│   └── vernier_sandbox/             # NEW: Warm Sandbox Pool runner (gVisor container)
│       ├── server.py                # Ephemeral slot manager + bundle cache + subprocess isolator
│       └── executor.py              # Resource-capped script/hook/bash runner
├── alembic/versions/
│   └── 0010_v2_0_harness_skills_and_checkpoints.py
├── Dockerfile.core                  # vernier-core + vernier-worker + web/dist
├── Dockerfile.harness               # vernier-harness (slim Python 3.12, no DuckDB/Pandera)
├── Dockerfile.sandbox               # vernier-sandbox (Python 3.12 + Node 22 + bash, non-root, no secrets)
└── compose.yaml                     # Local Docker dev (core, harness, sandbox, worker, pg, minio, redis)
```

---

## 2. Database Schema Specification (Migration `0010`)

All new tables must support **PostgreSQL 17 (`pgvector`)** as primary and retain **SQLite** compatibility for single-node dev tests.

### 2.1 Universal Plugins & Runtime Skills

```sql
CREATE TABLE plugins (
    plugin_id TEXT PRIMARY KEY,              -- kebab-case permanent identity (e.g. 'expense-reports')
    display_name TEXT NOT NULL,
    source_type TEXT NOT NULL,               -- 'git' | 'zip' | 'hub' | 'builtin' | 'learned'
    source_uri TEXT,
    active_version TEXT NOT NULL,
    active_sha256 TEXT NOT NULL,             -- S3 tarball content hash
    trust_tier TEXT NOT NULL,                -- 'tier_a_declarative' | 'tier_b_sandbox' | 'tier_c_mcp'
    status TEXT NOT NULL DEFAULT 'draft',    -- 'draft' | 'active' | 'disabled' | 'deprecated'
    scope TEXT NOT NULL DEFAULT 'project',   -- 'global' | 'project'
    project_id TEXT,                         -- NULL when scope='global'
    manifest_json JSONB NOT NULL,            -- Parsed .claude-plugin/plugin.json + component inventory
    approved_by TEXT,
    approved_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL
);

CREATE TABLE skills (
    skill_id TEXT PRIMARY KEY,               -- '<plugin_id>:<skill_name>' or '<skill_name>'
    plugin_id TEXT NOT NULL REFERENCES plugins(plugin_id) ON DELETE CASCADE,
    name TEXT NOT NULL,                      -- kebab-case, 1-64 chars
    description TEXT NOT NULL,               -- Level-0 trigger text (<= 1024 chars)
    version TEXT NOT NULL,
    bundle_sha256 TEXT NOT NULL,
    allowed_tools_json JSONB NOT NULL DEFAULT '[]',
    has_scripts BOOLEAN NOT NULL DEFAULT FALSE,
    has_hooks BOOLEAN NOT NULL DEFAULT FALSE,
    origin TEXT NOT NULL DEFAULT 'installed',-- 'builtin' | 'installed' | 'learned'
    status TEXT NOT NULL DEFAULT 'draft',    -- 'draft' | 'active' | 'deprecated'
    scope TEXT NOT NULL DEFAULT 'project',
    project_id TEXT,
    skill_md TEXT NOT NULL,                  -- Full SKILL.md body (Level 1)
    resources_json JSONB NOT NULL DEFAULT '[]', -- Relative paths under references/, assets/, scripts/
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL
);
CREATE INDEX idx_skills_active_scope ON skills(status, scope, project_id);
```

### 2.2 Hermes-Style Bounded Memory

```sql
CREATE TABLE agent_memory (
    memory_id TEXT PRIMARY KEY,              -- 'mem_prj_<project_id>' or 'mem_usr_<user_id>'
    scope TEXT NOT NULL,                     -- 'project' | 'user'
    owner_id TEXT NOT NULL,                  -- project_id or user_id
    content TEXT NOT NULL DEFAULT '',
    char_limit INTEGER NOT NULL DEFAULT 2500,-- Hard budget enforced on write
    version INTEGER NOT NULL DEFAULT 1,
    updated_by TEXT NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL,
    UNIQUE(scope, owner_id)
);
```

### 2.3 Checkpointed Runs & Distributed Bulk Jobs

```sql
CREATE TABLE run_checkpoints (
    run_id TEXT NOT NULL,
    step_index INTEGER NOT NULL,
    state TEXT NOT NULL,                     -- 'INIT'|'ROUTE'|'CONTEXT'|'THINK'|'GATE'|'ACT'|'VERIFY'|'COMMIT'
    bundle_pins_json JSONB NOT NULL,         -- {plugin_id: sha256} pinned at INIT
    frozen_memory_json JSONB NOT NULL,       -- Snapshot of project_memory + user_memory at INIT
    messages_json JSONB NOT NULL,            -- Full OpenAI-format transcript up to step_index
    observed_ids_json JSONB NOT NULL,        -- Verified evidence IDs observed so far
    observed_urls_json JSONB NOT NULL,       -- Verified URLs observed so far
    steps_used INTEGER NOT NULL DEFAULT 0,
    tokens_used INTEGER NOT NULL DEFAULT 0,
    active_ms INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (run_id, step_index)
);

CREATE TABLE batch_jobs (
    batch_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    created_by TEXT NOT NULL,
    job_type TEXT NOT NULL,                  -- 'bulk_ingest' | 'bulk_research' | 'bulk_transform'
    status TEXT NOT NULL DEFAULT 'queued',   -- 'queued'|'running'|'completed'|'partial_failed'|'failed'|'cancelled'
    total_items INTEGER NOT NULL,
    completed_items INTEGER NOT NULL DEFAULT 0,
    failed_items INTEGER NOT NULL DEFAULT 0,
    max_in_flight INTEGER NOT NULL DEFAULT 5,
    idempotency_key TEXT NOT NULL UNIQUE,
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL
);

CREATE TABLE batch_job_items (
    item_id TEXT PRIMARY KEY,
    batch_id TEXT NOT NULL REFERENCES batch_jobs(batch_id) ON DELETE CASCADE,
    item_index INTEGER NOT NULL,
    payload_json JSONB NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued',   -- 'queued'|'running'|'completed'|'failed'|'dlq'
    attempts INTEGER NOT NULL DEFAULT 0,
    max_retries INTEGER NOT NULL DEFAULT 3,
    run_id TEXT,                             -- Optional linked Run ID
    result_json JSONB,
    error TEXT,
    updated_at TIMESTAMPTZ NOT NULL
);
CREATE INDEX idx_batch_items_status ON batch_job_items(batch_id, status);
```

---

## 3. Inter-Service Contracts (`vernier_contracts`)

### 3.1 Principal Propagation (Zero-Trust)

`vernier-core` signs a short-lived HS256/EdDSA internal JWT (`X-Vernier-Principal`, TTL 15 minutes, refreshed on resume) when dispatching any job to `vernier-harness`:

```json
{
  "sub": "alice",
  "role": "analyst",
  "project_id": "prj_01abc",
  "capabilities": ["intelligence:read", "research:run", "data:write", "packs:write"],
  "run_id": "run_01xyz",
  "iat": 1766800000,
  "exp": 1766800900
}
```

`vernier-harness` forwards this token on every internal RPC call back to `vernier-core`. Core re-verifies the signature, enforces project scoping and RBAC, and executes data/egress operations without ever exposing database passwords or `OMNI_BI_MASTER_KEY` to the Harness.

### 3.2 Internal Core Data & Egress RPC (`vernier-core` `/internal/v1/*`)

| Endpoint | Purpose | Security Invariant |
| :--- | :--- | :--- |
| `POST /internal/v1/tools/execute` | Executes Core-owned tools (`duckdb_sql`, `doc_search`, `lookup_semantic`, `web_search`, `web_fetch`, `list_sources`, `create_view`, `record_decision`). | Validates `X-Vernier-Principal`, enforces `sql_guard`, `ProjectAnalyticsStore`, and `AcquisitionPipeline`. |
| `POST /internal/v1/actions/execute` | Executes an approved `Action` plugin (`export_report`, `notify`, `trigger_workflow`, `webhook`). | Requires `approval_id`; Core verifies `approval.status == 'approved'` and `args_digest` match before running. |
| `POST /internal/v1/runs/{run_id}/commit` | Atomically persists final `ViewSpec`s, patches `LivingReport`, upserts `Ontology` triples, and marks run `completed`. | Validates `observed_ids` and schema contracts. |
| `GET /internal/v1/projects/{id}/intel` | Returns Tier-1 Project Intelligence snapshot (Living Report outline, top 15 ontology nodes, active DuckDB tables). | Scoped strictly to `project_id` in token. |

### 3.3 Redis Streams & Pub/Sub Channels

| Primitive | Key / Channel Pattern | Consumer Group / Policy | Purpose |
| :--- | :--- | :--- | :--- |
| **Stream** | `vernier:jobs:harness:run` | Group `harness-workers`, `XACK`, `XAUTOCLAIM` (120s idle), max 5 retries -> `vernier:jobs:dlq` | Interactive & resumed agent runs. |
| **Stream** | `vernier:jobs:harness:batch` | Group `harness-workers`, `XACK`, `XAUTOCLAIM` (120s idle), max 4 retries -> `vernier:jobs:dlq` | Individual bulk fan-out sub-jobs. |
| **Stream** | `vernier:jobs:worker` | Group `core-workers`, `XACK`, `XAUTOCLAIM` (120s idle) | `pipeline_sync`, `dlq_replay`, `watch_eval`. |
| **Stream** | `vernier:learning:completed` | Group `reflector-workers`, `XACK` | Async verified-trace reflection for self-learning. |
| **Pub/Sub** | `vernier:events:run:<run_id>` | Ephemeral per SSE client (backed by Postgres `RunEvent` `seq` replay) | Live multi-replica SSE fan-out (`RunEvent` payloads). |
| **Pub/Sub** | `vernier:control:plugins:reloaded` | Broadcast to all `vernier-harness` pods | Instant zero-restart Skill/Plugin cache invalidation. |

### 3.4 Sandbox Execution Protocol (`vernier-harness` -> `vernier-sandbox`)

```json
// POST http://vernier-sandbox:8090/exec
{
  "run_id": "run_01xyz",
  "plugin_id": "expense-reports",
  "bundle_sha256": "e3b0c442...",
  "command": ["python3", "${CLAUDE_SKILL_DIR}/scripts/total.py", "/workspace/receipts.csv"],
  "skill_rel_dir": "skills/file-expense",
  "workspace_files": [
    {"path": "receipts.csv", "s3_key": "runs/run_01xyz/receipts.csv"}
  ],
  "timeout_seconds": 30,
  "max_output_bytes": 65536
}
```

Sandbox response returns `{exit_code, stdout, stderr, output_files: [{path, s3_key, sha256}], duration_ms, truncated}`.

---

## 4. Detailed Specification of the 7 Harness Pillars

### Pillar 1: Checkpointed Agent Loop (`vernier_harness/loop.py`)
- States: `INIT`, `ROUTE`, `CONTEXT`, `THINK`, `GATE`, `ACT`, `VERIFY`, `COMMIT`, `PAUSED_HITL`, `FAILED`, `CANCELLED`.
- Reads live limits from `config/agents.yaml` (now actually enforced!): `max_steps` (default 12), `max_tool_calls` (default 24), `default_timeout_seconds` (default 180s).
- On every `THINK` and `ACT` completion, writes a row to `run_checkpoints` **before** acknowledging or advancing.
- On crash recovery (`XAUTOCLAIM`-reclaimed Redis Stream entry), loads the latest `run_checkpoints` row for `run_id`, restores `messages`, `bundle_pins`, `frozen_memory`, `observed_ids`, and `steps_used`, and continues without repeating already-executed side effects.

### Pillar 2: Frozen-Prefix Context Manager (`vernier_harness/context.py`)
- Assembles messages in exact prefix-cache order:
  1. `SystemMessage[0]` (Frozen Prefix): Core analyst rules (`config/prompts/planner.yaml`) + Frozen Memory (`project_memory` + `user_memory` with `[used/limit chars]` header) + Level-0 Skill Index (`skill_id`, `description`, `triggers`).
  2. `SystemMessage[1]` (Project State, <= 700 tokens): Living Report outline, top 15 ontology nodes + 12 edges, active DuckDB table schemas.
  3. `SystemMessage[2]` (Thread Memory, <= 500 tokens): Rolling compressed summary (compressed every 4th turn via `fast` model) + last 3 verbatim turns.
  4. `UserMessage` + `ToolMessages` (Turn Evidence, dynamically pruned oldest-first if exceeding `max_context_tokens`).

### Pillar 3: Tool Router & Claude Code Compatibility (`vernier_harness/tools.py`, `skills_runtime.py`)
- **Progressive Disclosure Tools**:
  - `load_skill(skill_id)`: Returns Level-1 `SKILL.md` with `${CLAUDE_PLUGIN_ROOT}` -> `/plugins/<plugin_id>` and `${CLAUDE_SKILL_DIR}` -> `/plugins/<plugin_id>/<skill_rel_dir>`.
  - `read_skill_file(skill_id, rel_path)`: Reads `references/` or `assets/` from cached bundle (rejects `..`, symlinks, and files > 100 KB).
  - `run_skill_script(skill_id, script_path, args)`: Dispatches to `vernier-sandbox` only if `plugin.trust_tier == 'tier_b_sandbox'` and `plugin.status == 'active'`.
- **Claude Code Tool Alias Mapper**:
  - `WebSearch` -> Core `web_search`
  - `WebFetch` -> Core `web_fetch`
  - `Bash` / `Read` / `Write` / `Grep` -> Scoped `vernier-sandbox` commands confined to `/workspace` + read-only `/plugins/<plugin_id>`.
- **Commands & Subagents**:
  - `commands/<name>.md` registered as `/plugin:command` templates in `GET /v1/skills/commands`.
  - `agents/<name>.md` callable via `delegate_subagent(agent_name, task)` spawning a bounded child run (`max_depth = 1`, no recursive spawning) with `effective_tools = user_tools ∩ agent_allowed_tools`.

### Pillar 4: Hermes-Style Bounded Memory (`vernier_harness/memory.py`)
- Exposes `memory_update(scope: "project"|"user", op: "add"|"replace"|"remove", key_or_text, replacement?)`.
- Enforces strict character ceiling (`char_limit`); rejects writes that exceed budget with a structured error telling the model to compact or remove stale entries first.
- Writes immediately to Postgres `agent_memory` with optimistic locking (`version = version + 1`), while the active run's prompt keeps its **frozen snapshot** from `INIT` to preserve LLM prompt caching.

### Pillar 5: Zero-Trust Permission Gate (`vernier_harness/permission.py`)
- Evaluates every tool call, script run, hook, and MCP invocation against:
  1. `PrincipalContext.capabilities` (from Core JWT)
  2. Active skill's `allowed-tools` (strict intersection, never elevation)
  3. `config/access.yaml` policies
  4. `Action.requires_approval` (always returns `ASK` -> writes `ApprovalRequest` with SHA-256 `args_digest`, checkpoints `PAUSED_HITL`, emits `approval_required`, `XACK`s the Redis Stream entry to free the pod slot).

### Pillar 6: Pre-Commit Verifier (`vernier_harness/verifier.py`)
- Runs before `COMMIT`:
  1. Replaces any citation ID not in `observed_ids` with `"unverified-source"` and records `unverified_ids`.
  2. Runs `ensure_mandatory_view()` (`auto_visualizer.py`) if the run emitted zero `ViewSpec`s.
  3. Validates all `ViewSpec` and `ReportPatch` payloads against Pydantic models.
  4. For `decision` intent runs (non-mock), runs one `fast`-tier numeric consistency check comparing cited figures against `duckdb_sql` tool outputs and attaches any mismatch as an `uncertainty_flag` on `ExecutionProvenance`.

### Pillar 7: Hermes-Style Self-Learning Reflector (`vernier_harness/reflector.py`)
- Consumes `vernier:learning:completed` via Redis Stream consumer group `reflector-workers`.
- **Prompt-Injection Firewall**: Reads ONLY structured `RunEvent` metadata (`tool_call`, `tool_result`, `sql_failure`, `approval_resolved`, `decision_outcome`) and user feedback—**never raw web HTML or document bodies**.
- **Triggers**:
  1. SQL error followed by verified recovery on the same query -> drafts/updates a `sql-recovery-<table_or_pattern>` skill.
  2. Recurring successful multi-step tool sequence (3+ times in a project) -> drafts a procedural `SKILL.md` workflow with `origin="learned"`, `status="draft"`.
  3. Explicit user rejection / feedback note -> proposes a targeted patch to an existing learned skill or `project_memory`.
- **Governance**: Drafts appear in the UI Skills/Learning drawer with a Markdown diff. Only an `approver` or `admin` can promote `draft -> active`, which publishes `control.plugins.reloaded` and hot-reloads across all Harness pods.

---

## 5. Phased Implementation Roadmap (For Coding Agents)

Execute these 6 phases strictly in order; every phase must keep existing v1.2 `pytest` and Playwright E2E suites green.

| Phase | Scope | Concrete Deliverables | Acceptance Criteria / Gate |
| :--- | :--- | :--- | :--- |
| **Phase 1: Storage & Bus Parity** | Core backing services | `PostgresStore` (`asyncpg` + `pgvector`), `S3BlobStore` (MinIO/S3), `RedisEventBus` (`redis.asyncio`), Migration `0010`. | Full `tests/unit/test_sqlite_store.py` contract suite passes against both SQLite and Postgres; DuckDB queries Silver Parquet from MinIO; SSE streams work across 2 `vernier-core` replicas. |
| **Phase 2: Shared Contracts & Internal RPC** | Service seam | `vernier_contracts/` package, signed `X-Vernier-Principal` JWT, `/internal/v1/*` routes in `vernier-core`. | Unit & integration tests prove Harness cannot run SQL outside project scope, cannot execute unapproved actions, and cannot forge principals. |
| **Phase 3: Extract 7-Pillar Harness** | `vernier_harness` service | `loop.py` (with `max_steps` + `run_checkpoints`), `context.py`, `tools.py`, `memory.py`, `permission.py`, `verifier.py`, `orchestrator.py`, `Dockerfile.harness`. | Kill a `vernier-harness` pod mid-run -> second pod resumes from checkpoint and completes with identical provenance; HITL pause holds zero worker slots. |
| **Phase 4: Universal Plugin Importer & Sandbox Pool** | Runtime Claude Code / Hermes skills | `bundle_importer.py`, `/v1/plugins/install`, `skills_runtime.py` hot-reload, `vernier_sandbox` (gVisor) + Claude Code tool alias mapper. | Install a real `.claude-plugin/plugin.json` zip with `SKILL.md` + `scripts/*.py` at runtime -> executes in Sandbox with zero restarts; verify sandbox cannot reach Postgres, Core secrets, or metadata IP. |
| **Phase 5: Bulk Orchestration & Self-Learning** | Scale + Hermes Reflector | `BatchJob` fan-out/fan-in with per-item retries & DLQ; `reflector.py` drafting `SKILL.md` PRs; unify `ResearchPack`/`Playbook`/`Adaptation` UI into Skills Catalog. | 50-item bulk batch with 5 injected poison pills completes 45 items and quarantines 5 to DLQ; SQL error recovery drafts a `SKILL.md` that activates on approval without restart. |
| **Phase 6: Helm Chart & Local K8s Verification** | Packaging & Ops | `charts/vernier/` (`values-local.yaml`, `values-prod.yaml`), Alembic `pre-upgrade` Hook Job, `NetworkPolicy`, HPA, PDB, `kind`/`k3d` smoke test script. | `helm install vernier ./charts/vernier -f values-local.yaml` reaches 100% Ready in `kind`; Playwright E2E passes against the K8s Ingress. |

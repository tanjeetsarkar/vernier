# Vernier v2.0 — Coding-Agent Reference (Contracts, Plugin Importer & Helm Blueprint)

**Audience:** Coding Agents (Helium / Hydrogen) & Platform Engineers  
**Purpose:** Machine-actionable schemas, RPC contracts, Redis Streams & Pub/Sub topology, Claude Code / `agentskills.io` parser rules, Helm chart blueprint, and verification gates to implement Vernier v2.0 without ambiguity.

> **As-Built Reconciliation Note (Phases 1–5):** The implemented codebase uses `status="draft"` (not `"pending_approval"`) per migration `0010`, root `Dockerfile` (not `Dockerfile.core`) for Core/Worker, `/plugins/<plugin_id>/<bundle_sha256>` (not `/mnt/plugins/...`) inside `vernier-sandbox`, and `SandboxInlineFile` (zero S3 credentials in Sandbox) rather than `WorkspaceFileRef`.

---

## 1. Shared Contracts Package (`packages/vernier_contracts/`)

All cross-service payloads between `vernier-core`, `vernier-harness`, and `vernier-sandbox` MUST import their Pydantic v2 models from `vernier_contracts` (zero duplicated dataclasses).

### 1.1 Authentication & Principal Context (`auth.py`)

```python
from datetime import datetime
from typing import Literal
from pydantic import BaseModel, Field

Role = Literal["viewer", "analyst", "approver", "admin"]

class PrincipalClaims(BaseModel):
    sub: str                         # user_id (UUID)
    org_id: str                      # tenant / workspace UUID
    role: Role
    run_id: str | None = None        # bound when scoped to an active run
    scopes: list[str] = Field(default_factory=list)
    iss: str = "vernier-core"
    aud: str = "vernier-internal"
    exp: datetime
```

- **Header**: `X-Vernier-Principal: Bearer <HS256/EdDSA JWT>` (TTL: `300s`, refreshed by Harness via Core `/internal/v1/auth/refresh` on long runs).
- **Rule**: `vernier-harness` MUST pass this header verbatim on every `/internal/v1/*` call to Core and MUST NEVER trust `user_id` or `org_id` from LLM tool arguments.

### 1.2 Run Dispatch & Checkpointing (`runs.py`)

```python
from typing import Any, Literal
from pydantic import BaseModel, Field

RunState = Literal[
    "PENDING", "PLANNING", "ACTING", "VERIFYING",
    "WAITING_APPROVAL", "COMPLETED", "FAILED", "CANCELLED"
]

class RunBudget(BaseModel):
    max_steps: int = 25
    max_tool_calls: int = 40
    max_tokens: int = 120_000
    wall_clock_seconds: int = 600

class RunDispatchEvent(BaseModel):
    run_id: str
    batch_id: str | None = None
    org_id: str
    user_id: str
    role: Role
    prompt: str
    dataset_ids: list[str] = Field(default_factory=list)
    report_id: str | None = None
    pinned_plugin_bundles: dict[str, str] = Field(default_factory=dict)  # plugin_id -> bundle_sha256
    budget: RunBudget = Field(default_factory=RunBudget)
    idempotency_key: str

class RunCheckpoint(BaseModel):
    run_id: str
    step_index: int
    state: RunState
    frozen_prefix_hash: str          # SHA-256 of pinned system prompt + memory + L0 catalog
    messages_json: list[dict[str, Any]]
    tool_calls_count: int
    tokens_used: int
    pending_approval_id: str | None = None
    last_error: str | None = None
```

### 1.3 Sandbox Execution Contract (`sandbox.py`)

```python
from pydantic import BaseModel, Field

class SandboxExecRequest(BaseModel):
    run_id: str
    plugin_id: str
    bundle_sha256: str               # Sandbox fetches/verifies read-only bundle from S3 cache
    entrypoint: str                  # Relative path inside ${CLAUDE_PLUGIN_ROOT}, e.g. "scripts/analyze.py"
    args: list[str] = Field(default_factory=list)
    stdin_payload: str | None = None
    env_allowlist: dict[str, str] = Field(default_factory=dict)  # Non-secret params only
    timeout_seconds: int = Field(default=60, ge=1, le=300)
    max_output_bytes: int = 262_144  # 256 KiB cap

class SandboxExecResponse(BaseModel):
    exit_code: int
    stdout: str
    stderr: str
    duration_ms: int
    truncated: bool = False
    produced_artifacts: list[str] = Field(default_factory=list)  # S3 keys uploaded from /workspace/out
```

---

## 2. Core Internal RPC Specification (`/internal/v1/*`)

`vernier-core` exposes these routes on port `8000` alongside the public API, **blocked at Ingress** and restricted by Kubernetes `NetworkPolicy` (an optional future split can move them onto a dedicated port `8081`). Every endpoint requires `X-Vernier-Principal` JWT (plus `X-Vernier-Service-Auth`, required for `/internal/v1/auth/reissue`).

| Method & Path | Purpose | Request Body / Params | Response & Guarantees |
| :--- | :--- | :--- | :--- |
| `POST /internal/v1/sql/query` | Execute read-only SQL over Silver Parquet via ephemeral `:memory:` DuckDB. | `{dataset_id, sql, limit}` | `{columns, rows, row_count, snapshot_id, execution_ms}`. Enforces `sql_guard.py` + `allowed_paths`. |
| `GET /internal/v1/datasets` | List accessible datasets & schemas for the principal's `org_id`. | `?ids=...` | `{datasets: [{id, name, snapshot_id, schema, row_count}]}` |
| `POST /internal/v1/reports/{id}/blocks` | Apply verified Living Report block updates via `block_matcher.py`. | `{run_id, blocks, citations}` | `{report_id, updated_blocks, version}` |
| `POST /internal/v1/ontology/search` | Query Semantic Layer metrics, terms, and entity graph. | `{query, top_k}` | `{matches: [{entity_id, kind, definition, sql_expr}]}` |
| `POST /internal/v1/acquire/fetch` | SSRF-safe web search or URL fetch (`WebSearch` / `WebFetch` alias). | `{mode: "search"\|"fetch", query_or_url}` | `{status, content_text, source_url, fetched_at}`. Blocks RFC1918, loopback, link-local, metadata IPs. |
| `POST /internal/v1/approvals` | Create a HITL approval gate bound to `args_digest`. | `{run_id, tool_name, args_digest, summary}` | `{approval_id, status: "PENDING"}` |
| `GET /internal/v1/approvals/{id}` | Poll or verify approval decision + `args_digest` match. | — | `{approval_id, status, decided_by, args_digest}` |
| `POST /internal/v1/audit/events` | Append immutable audit event for tool call, approval, or skill install. | `{run_id, actor, action, resource, metadata}` | `202 Accepted` |

---

## 3. Redis Streams & Pub/Sub Topology Specification

Initialize all Redis Streams and consumer groups idempotently on startup (`XGROUP CREATE ... MKSTREAM`, ignoring `BUSYGROUP`, in `vernier_contracts/redis_setup.py`). Production Redis MUST enable AOF persistence (`appendonly yes`, `appendfsync everysec`) and TLS/AUTH.

| Primitive | Key / Channel | Consumer Group | Retention / Idle Policy | Purpose |
| :--- | :--- | :--- | :--- | :--- |
| **Stream** | `vernier:jobs:harness:run` | `harness-workers` | `MAXLEN ~ 50000`, `XAUTOCLAIM` min-idle `120000ms` | Durable interactive & resumed run dispatch. |
| **Stream** | `vernier:jobs:harness:batch` | `harness-workers` | `MAXLEN ~ 100000`, `XAUTOCLAIM` min-idle `120000ms` | Bulk batch fan-out sub-jobs. |
| **Stream** | `vernier:jobs:worker` | `core-workers` | `MAXLEN ~ 50000`, `XAUTOCLAIM` min-idle `120000ms` | Core background jobs (`pipeline_sync`, `watch_eval`). |
| **Stream** | `vernier:jobs:dlq` | — | `MAXLEN ~ 10000` | Dead-letter stream for jobs exceeding max delivery count (`5`). |
| **Stream** | `vernier:learning:completed` | `reflector-workers` | `MAXLEN ~ 20000` | Async verified-trace self-learning jobs. |
| **Pub/Sub** | `vernier:events:run:<run_id>` | — (ephemeral) | Fire-and-forget (Postgres `RunEvent` backs `Last-Event-ID` replay) | Real-time multi-replica SSE streaming from Harness -> Core -> UI. |
| **Pub/Sub** | `vernier:control:plugins:reloaded` | — (broadcast) | Fire-and-forget to all subscribed Harness pods | Instant zero-restart Skill/Plugin cache invalidation. |

**Consumer & Crash-Recovery Rules (`redis.asyncio`):**
- Each Harness pod uses its Kubernetes Pod name (`HOSTNAME`) as the consumer ID in `XREADGROUP GROUP harness-workers <pod_name> COUNT 1 BLOCK 5000 STREAMS vernier:jobs:harness:run vernier:jobs:harness:batch > >`.
- A background reaper task runs `XAUTOCLAIM <stream> harness-workers <pod_name> 120000 0-0 COUNT 10` every `30s` to reclaim entries from crashed or evicted pods.
- On `SIGTERM` (Kubernetes pod termination), Harness stops calling `XREADGROUP`, flushes the active step checkpoint to Postgres, leaves the uncompleted entry un-ACKed (or re-enqueues a `resume` entry and `XACK`s the old one), and exits cleanly within `terminationGracePeriodSeconds: 45`.
- Before executing a reclaimed entry, Harness checks its delivery count via `XPENDING`; if `delivery_count > 5`, Harness writes the payload to `vernier:jobs:dlq`, `XACK`s the original entry, and marks the run `FAILED` in Postgres.

---

## 4. Universal Plugin Importer & Runtime Loader Specification

`POST /v1/plugins/install` accepts `{source_type: "git"|"zip"|"agentskills", url_or_slug, ref, auto_enable: false}`.

### 4.1 Supported Package Formats & Parsing Rules

| Format | Detection Marker | Parsed Components |
| :--- | :--- | :--- |
| **Claude Code Plugin** | `.claude-plugin/plugin.json` at repo/archive root | `name`, `version`, `description`, `skills/*/SKILL.md`, `commands/*.md`, `agents/*.md`, `hooks/hooks.json`, `.mcp.json` |
| **`agentskills.io` / Hermes Skill** | `SKILL.md` at root or `skills/<name>/SKILL.md` | YAML frontmatter (`name`, `description`, `allowed-tools`, `license`, `metadata`) + Markdown instructions + optional `scripts/`, `references/`, `assets/` |

### 4.2 Variable Substitution & Path Hygiene
- `${CLAUDE_PLUGIN_ROOT}` resolves to `/plugins/<plugin_id>/<bundle_sha256>` (mounted **read-only** inside `vernier-sandbox`).
- `${CLAUDE_SKILL_DIR}` resolves to `${CLAUDE_PLUGIN_ROOT}/skills/<skill_name>`.
- **Reject on Install**: Any symlink escaping the archive root, path traversal (`..`), binary executables > 50 MB, or unparseable JSON/YAML frontmatter.

### 4.3 Trust Tier Classification (Automatic at Install Time)

| Tier | Trigger Condition | Default Activation | Runtime Execution Target |
| :--- | :--- | :--- | :--- |
| **Tier A** | Only `.md`, `.txt`, `.json`, `.yaml` docs/prompts/skills (no `scripts/`, no `hooks/`, no `.mcp.json`). | `active` (if `analyst`+ and policy permits) | In-memory L0/L1/L2 progressive disclosure inside `vernier-harness`. |
| **Tier B** | Contains `scripts/*` or `hooks/hooks.json` executable commands. | `draft` (requires `admin` approval) | `vernier-sandbox` warm gVisor pool (`POST /exec`), zero secrets, deny-all egress. |
| **Tier C** | Contains `.mcp.json` defining external/stdio MCP servers. | `draft` (requires `admin` + egress allowlist) | Scoped MCP Gateway sidecar with explicit domain allowlist. |

### 4.4 Claude Code Tool Alias Mapper (`tool_router.py`)

When an imported Claude Code skill declares `allowed-tools` or instructs the model to call standard Claude Code tool names, `ToolRouter` maps them deterministically:

| Claude Code Tool Name | Vernier v2.0 Target | Policy Enforcement |
| :--- | :--- | :--- |
| `WebSearch`, `WebFetch` | Core `POST /internal/v1/acquire/fetch` | SSRF protection + audit log |
| `Bash` | Sandbox `POST /exec` (`/bin/sh -c ...`) | Tier B gVisor, zero secrets, deny-all NetPol |
| `Read`, `Glob`, `Grep` | Sandbox read-only helper over `${CLAUDE_PLUGIN_ROOT}` & `/workspace` | Path-jailed to run workspace & bundle |
| `Write`, `Edit` | Sandbox `/workspace/out` writer | Scoped to ephemeral run workspace only |
| `SQL` / `VernierQuery` | Core `POST /internal/v1/sql/query` | `sql_guard.py` + `:memory:` DuckDB |

---

## 5. Helm Chart Blueprint (`charts/vernier/`)

```text
charts/vernier/
├── Chart.yaml                     # AppVersion 2.0.0 (self-contained; optional stateful templates toggled via values)
├── values.yaml                    # Production-safe defaults
├── values-local.yaml              # kind overrides (in-cluster Postgres/Redis/MinIO, 1 replica, lower CPU/RAM, no gVisor)
├── values-prod.yaml               # External RDS/CloudSQL, S3/GCS, Managed Redis/Sentinel, gVisor RuntimeClass, HPA/PDB
└── templates/
    ├── _helpers.tpl
    ├── configmap-config.yaml      # Non-secret config/*.yaml + config/prompts/planner.yaml
    ├── secret-refs.yaml           # Optional dev-only Secret (default create: false; prefer pre-created/ExternalSecrets)
    ├── statefulset-postgres.yaml  # Optional local pgvector:pg17 StatefulSet + Service + PVC
    ├── statefulset-redis.yaml     # Optional local redis:7.4-alpine (AOF) StatefulSet + Service + PVC
    ├── statefulset-minio.yaml     # Optional local MinIO StatefulSet + Service + PVC
    ├── job-migrate.yaml           # regular Job on install (no --wait deadlock); pre-upgrade hook on upgrade
    ├── deployment-core.yaml       # vernier-core (:8000; wait-for-schema initContainer)
    ├── service-core.yaml          # ClusterIP exposing 8000
    ├── deployment-worker.yaml     # vernier-worker (`omni-bi worker` + core batch consumer)
    ├── deployment-harness.yaml    # vernier-harness (:8082; terminationGracePeriodSeconds: 45)
    ├── service-harness.yaml       # ClusterIP exposing 8082 for probes
    ├── deployment-sandbox.yaml    # vernier-sandbox warm pool (:8090; readOnlyRootFilesystem: true, zero secrets)
    ├── service-sandbox.yaml       # Internal ClusterIP exposing 8090
    ├── hpa.yaml                   # HPAs for harness & sandbox (+ optional KEDA ScaledObject, default off)
    ├── ingress.yaml               # Routes / -> vernier-core:8000 (blocks /internal, SSE buffering off)
    ├── networkpolicy.yaml         # Default-deny egress on sandbox; least-privilege rules for core/harness/worker
    ├── pdb.yaml                   # PodDisruptionBudget (minAvailable: 1 for core & harness)
    └── tests/
        └── test-smoke.yaml        # helm test pod checking /healthz, /readyz, and /internal auth enforcement
```

---

## 6. Coding-Agent Guardrails & Verification Matrix

### 6.1 Strict "Do Not Break" Rules for Helium / Hydrogen
1. **Never weaken `sql_guard.py` or DuckDB isolation**: Keep ephemeral `:memory:` connections, `enable_external_access=false`, `lock_configuration=true`, and single `SELECT` AST validation intact.
2. **Never pass secrets to Harness or Sandbox**: Fernet decryption stays exclusively in `vernier-core`.
3. **Never let `Reflector` auto-activate skills**: Self-learned `SKILL.md` proposals MUST default to `status="draft"` and require an explicit `approver`/`admin` API call to activate.
4. **Never break single-node dev**: Keep `STORE_BACKEND=sqlite` passing all existing v1.2 unit tests.
5. **Enforce budgets at the engine level**: `RunEngine` MUST check `step_index < budget.max_steps`, `tokens_used < budget.max_tokens`, and `elapsed < budget.wall_clock_seconds` on every loop iteration (fixing the v1.2 `max_steps` gap).

### 6.2 Phase-by-Phase Automated Verification Matrix

| Phase | Required Test Suites | Pass Gate |
| :--- | :--- | :--- |
| **Phase 1: Storage & Bus** | `tests/store/test_postgres_parity.py`, `tests/blob/test_s3_store.py`, `tests/bus/test_redis_streams.py` | 100% parity between `SQLiteStore` and `PostgresStore`; Migration `0010` upgrades and downgrades cleanly. |
| **Phase 2: Core RPC & Auth** | `tests/internal_rpc/test_principal_jwt.py`, `tests/internal_rpc/test_sql_and_acquire.py` | Missing/expired/tampered JWT returns `401`; cross-org query returns `403`; SSRF to `169.254.169.254` returns `400`. |
| **Phase 3: 7-Pillar Harness** | `tests/harness/test_checkpoint_resume.py`, `tests/harness/test_memory_bounds.py`, `tests/harness/test_hitl_digest.py` | Simulated crash at step 4 resumes at step 5 with identical frozen prefix; memory caps enforced; altered args rejected by SHA-256 digest. |
| **Phase 4: Universal Plugins & Sandbox** | `tests/plugins/test_claude_code_importer.py`, `tests/plugins/test_agentskills_importer.py`, `tests/sandbox/test_isolation.py` | Real Claude Code plugin & `SKILL.md` install and execute without restart; Tier B script fails to reach internet or read secrets. |
| **Phase 5: Self-Learning Reflector** | `tests/harness/test_reflector_safety.py` | Prompt injection in fetched web HTML never propagates into generated `SKILL.md`; drafts remain inactive until approved. |
| **Phase 6: Docker, `kind` & Helm** | `helm lint charts/vernier`, `helm test vernier`, `tests/e2e/test_k8s_bulk_chaos.py` | 50-run batch completes `50/50` while 1 Harness pod is killed mid-batch; hot-reload propagates to all pods in `< 2s`. |

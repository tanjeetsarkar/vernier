# Vernier v2.0 / v2.1 — Coding-Agent Reference (Contracts, Plugin Importer & Helm Blueprint)

**Audience:** Coding Agents (Helium / Hydrogen) & Platform Engineers  
**Purpose:** Machine-actionable schemas, RPC contracts, Redis Streams & Pub/Sub topology, Claude Code / `agentskills.io` parser rules, Helm chart blueprint, and verification gates to implement Vernier v2.x without ambiguity.

> **As-Built Reconciliation Note (v2.0 Phases 1–5 + v2.1 Phases 1–2):**
> - Shared contracts live at **`src/vernier_contracts/`** (not `packages/vernier_contracts/`), including `settings_v2.py` (`RuntimeLimitsConfig`, `SecuritySettingsConfig`, `ModelCatalogItem`, `LlmProviderPublic`, `UserPreferences`, `SettingsUpdatedEvent`).
> - Migrations run through **`0012_drop_legacy_v01_entities`** (`SCHEMA_VERSION = 14`; `entities`/`edges` dropped; `0011` added `report_blueprints`, `report_version_diffs`, `runtime_settings`, `llm_providers`, and `local_users` quota/pref columns).
> - Uses `status="draft"` (not `"pending_approval"`), root `Dockerfile` (not `Dockerfile.core`) for Core/Worker, `/plugins/<plugin_id>/<bundle_sha256>` (not `/mnt/plugins/...`) inside `vernier-sandbox`, and `SandboxInlineFile` (zero S3 credentials in Sandbox).
> - **v2.1 Zero-Trust LLM Gateway:** Default `LLM_GATEWAY_MODE=core` (`CoreGatewayHarnessLLM` → `POST /internal/v1/llm/chat` → `src/omni_bi/llm_gateway.py`). Harness holds no LLM API keys; `openrouter` (`openrouter/free`) and `ollama-local` (`nomic-embed-text`) are seeded idempotently at startup (`ensure_default_providers()`).
> - **v2.1 5-Layer Prompt:** `src/vernier_harness/prompts.py` (`LAYER_0_CONSTITUTION`–`LAYER_4_DYNAMIC_TEMPLATE`, Slot 0 `_cache_breakpoint: True` after Layer 2) plus `<untrusted_data>` quarantine with `escape_untrusted_tags()`.

---

## 1. Shared Contracts Package (`src/vernier_contracts/`)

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

- **Header**: `X-Vernier-Principal: Bearer <HS256 JWT>` (default `INTERNAL_JWT_TTL_SECONDS=900`, refreshed by Harness via Core `POST /internal/v1/auth/refresh`, or reissued via `POST /internal/v1/auth/reissue` with `X-Vernier-Service-Auth`).
- **Rule**: `vernier-harness` MUST pass this header verbatim on every `/internal/v1/*` call to Core and MUST NEVER trust `user_id` or `org_id`/`project_id` from LLM tool arguments.
- **v2.1 additions in `jobs.py` / `settings_v2.py`:** `RunJob` includes `model_id: str | None = None` and `monthly_remaining_tokens: int | None = None`. `RuntimeLimitsConfig` includes `allow_user_model_override: bool = True`.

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

## 2. Core Internal RPC Specification (`/internal/v1/*` — As-Built 12 Routes)

`vernier-core` exposes **12 routes** on port `8000` (11 in `src/omni_bi/api/routes/internal_rpc.py` + 1 in `src/omni_bi/api/routes/internal_plugins.py`), **blocked at Ingress** and restricted by Kubernetes `NetworkPolicy`. Every endpoint requires `X-Vernier-Principal` JWT (plus optional `X-Vernier-Service-Auth`, **mandatory** for `/internal/v1/auth/reissue`).

| Method & Path | Purpose | Guarantees / Key Contract |
| :--- | :--- | :--- |
| `GET /internal/v1/tools` | List offered Core tool/action JSON schemas. | Filtered by server `web_policy()` so slim Harness never imports `omni_bi`. |
| `POST /internal/v1/tools/execute` | Execute one non-action Core tool (`duckdb_sql`, `doc_search`, `web_search`, `web_fetch`, `lookup_semantic`, `create_view`, `record_decision`, etc.). | Scoped to JWT `project_id`; verifies `observed_ids` in DB; records decision source yield; `sql_guard.py` + `:memory:` DuckDB. |
| `POST /internal/v1/actions/execute` | Execute one HITL-approved Action plugin. | Constant-time SHA-256 `args_digest` check + atomic CAS `claim_approval_execution()` (`409` on replay). |
| `POST /internal/v1/runs/{run_id}/commit` | Persist views, patch `LivingReport`, extract ontology (`45s` fallback), complete run. | Scrubs unverified IDs; mandatory `ViewSpec` fallback; publishes `run_completed`. |
| `GET /internal/v1/projects/{project_id}/intel` | Fetch enriched Tier-1 `ProjectIntelSnapshot`. | Includes `project_name`, `deployment_mode`, `datasets`, `documents`, `semantic_metrics_md`, `active_pack`, `web_search_enabled`. `403` on project mismatch. |
| `POST /internal/v1/llm/chat` | Zero-trust Core LLM Gateway (`LLM_GATEWAY_MODE=core`). | `InternalLlmChatRequest` → `InternalLlmChatResponse`. Resolves allowed model (`403`/`503`), decrypts key Core-only, enforces SSRF (`ALLOW_PRIVATE_LLM_HOSTS`), translates Anthropic `_cache_breakpoint` / Gemini, returns `cached_tokens` & `estimated_cost_usd`. |
| `POST /internal/v1/auth/refresh` | Re-mint short-lived `X-Vernier-Principal` JWT. | Checks project membership override. |
| `POST /internal/v1/auth/reissue` | Reissue JWT after crash/PEL expiry (`reissue_router`). | Requires `X-Vernier-Service-Auth`, HS256 sig, `<= 24h` age, and `run.status in {"queued", "running"}`. |
| `POST /internal/v1/approvals` | Create pending HITL `ApprovalRequest`. | Server computes `args_digest`; returns `201`. |
| `GET /internal/v1/approvals/{approval_id}` | Read approval status & digest. | Scoped to JWT `project_id`. |
| `POST /internal/v1/audit/events` | Append sanitized `AuditEvent`. | Forces `actor_id`, `actor_role`, `project_id` from JWT; returns `202`. |
| `GET /internal/v1/plugins/{plugin_id}/bundles/{bundle_sha256}` | Stream immutable plugin `.tar.gz` bundle (`internal_plugins.py`). | Authorized against `active_sha256` / `version_history` and `project_id`/`global`; keeps S3 creds inside Core. |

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
| **Pub/Sub** | `vernier:control:settings:updated` | — (broadcast) | Fire-and-forget + `30.0s` periodic safety poll (`orchestrator.py`) | Zero-restart DB `runtime_settings` / `llm_providers` hot-reload (`settings.reloaded`). |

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
| `WebSearch`, `WebFetch` | Core `POST /internal/v1/tools/execute` (`web_search` / `web_fetch`) | SSRF protection + `<untrusted_data>` quarantine + audit log |
| `Bash` | Sandbox `POST /exec` (`/bin/sh -c ...`) | Tier B gVisor, zero secrets, deny-all NetPol |
| `Read`, `Glob`, `Grep` | Sandbox read-only helper over `${CLAUDE_PLUGIN_ROOT}` & `/workspace` | Path-jailed to run workspace & bundle |
| `Write`, `Edit` | Sandbox `/workspace/out` writer | Scoped to ephemeral run workspace only |
| `SQL` / `VernierQuery` | Core `POST /internal/v1/tools/execute` (`duckdb_sql`) | `sql_guard.py` + `:memory:` DuckDB |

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
    ├── deployment-core.yaml       # vernier-core (:8000; wait-for-schema >= 14; DEPLOYMENT_MODE)
    ├── service-core.yaml          # ClusterIP exposing 8000
    ├── deployment-worker.yaml     # vernier-worker (`omni-bi worker` + core batch consumer)
    ├── deployment-harness.yaml    # vernier-harness (:8082; terminationGracePeriodSeconds: 45; LLM_GATEWAY_MODE=core)
    ├── service-harness.yaml       # ClusterIP exposing 8082 for probes
    ├── deployment-sandbox.yaml    # vernier-sandbox warm pool (:8090; readOnlyRootFilesystem: true, zero secrets)
    ├── service-sandbox.yaml       # Internal ClusterIP exposing 8090
    ├── deployment-searxng.yaml    # Optional SearXNG (:8080) Deployment + ConfigMap
    ├── deployment-docling.yaml    # Optional Docling Serve (:5001) Deployment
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
2. **Never pass secrets or provider keys to Harness or Sandbox**: Fernet decryption stays exclusively in `vernier-core`; under `LLM_GATEWAY_MODE=core`, Harness calls `POST /internal/v1/llm/chat` and never receives `llm_providers` API keys.
3. **Never let `Reflector` auto-activate skills**: Self-learned `SKILL.md` proposals MUST default to `status="draft"` and require an explicit `approver`/`admin` API call to activate.
4. **Never break single-node dev**: Keep `STORE_BACKEND=sqlite` passing all existing unit tests.
5. **Enforce DB-backed budgets at the engine level**: Operational limits (`max_steps`, `max_tool_calls`, `max_tokens_per_run`, `wall_clock_seconds`, `llm_timeout_seconds`, `sandbox_timeout_seconds`, `allow_user_model_override`) come strictly from `runtime_settings` (Admin UI), never YAML. `loop.py` enforces `override_keys` for `max_tokens` capped by `RunJob.monthly_remaining_tokens`.

### 6.2 Phase-by-Phase Automated Verification Matrix

| Phase | Required Test Suites | Pass Gate |
| :--- | :--- | :--- |
| **Phase 1: Storage & Bus** | `tests/store/test_postgres_parity.py`, `tests/blob/test_s3_store.py`, `tests/bus/test_redis_streams.py` | 100% parity between `SQLiteStore` and `PostgresStore`; Migration `0010` upgrades and downgrades cleanly. |
| **Phase 2: Core RPC & Auth** | `tests/internal_rpc/test_principal_jwt.py`, `tests/internal_rpc/test_sql_and_acquire.py` | Missing/expired/tampered JWT returns `401`; cross-org query returns `403`; SSRF to `169.254.169.254` returns `400`. |
| **Phase 3: 7-Pillar Harness** | `tests/harness/test_checkpoint_resume.py`, `tests/harness/test_memory_bounds.py`, `tests/harness/test_hitl_digest.py` | Simulated crash at step 4 resumes at step 5 with identical frozen prefix; memory caps enforced; altered args rejected by SHA-256 digest. |
| **Phase 4: Universal Plugins & Sandbox** | `tests/plugins/test_claude_code_importer.py`, `tests/plugins/test_agentskills_importer.py`, `tests/sandbox/test_isolation.py` | Real Claude Code plugin & `SKILL.md` install and execute without restart; Tier B script fails to reach internet or read secrets. |
| **Phase 5: Self-Learning Reflector** | `tests/harness/test_reflector_safety.py` | Prompt injection in fetched web HTML never propagates into generated `SKILL.md`; drafts remain inactive until approved. |
| **Phase 6: Docker, `kind` & Helm** | `helm lint charts/vernier`, `helm test vernier`, `tests/e2e/test_k8s_bulk_chaos.py` | 50-run batch completes `50/50` while 1 Harness pod is killed mid-batch; hot-reload propagates to all pods in `< 2s`. |

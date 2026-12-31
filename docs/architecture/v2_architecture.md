# ARCHITECTURE.md — Vernier (`omni-bi`) v2.0 / v2.1 Distributed Architecture

> **Status:** As-built through **v2.1 Phase 5** (migrations `0001`–`0012`, `SCHEMA_VERSION = 14`; Blueprints, Rich Viz, Diffs, Fact-Check PDF/DOCX/SVG exports, Playbook/Pack visual builders, 3 Starter Briefs, UI de-jargon, and unified Python `vernier` ops CLI).

## 1. Architectural Vision

Vernier v2.x evolves the v1.2 local-first hybrid BI platform into a **cloud-native, Kubernetes-ready distributed architecture** while preserving 100% of the v1.2 data, analytics, and security core—and keeping Docker Compose development fast and effortless (with SQLite/local/memory adapters retained solely for fast offline unit tests).

Four design principles govern v2.1:

1. **Protect the Core**: Vernier's Medallion data pipeline (`Bronze -> Pandera -> Silver Parquet`), lock-free sandboxed `:memory:` DuckDB engine, Semantic Layer, Living Reports, Ontology Graph, SSRF-hardened Public Acquisition Pipeline, and Auth/RBAC/Audit plane remain the authoritative **Core Control & Data Plane** (`vernier-api` / `vernier-core`).
2. **Extract & Engineer the Harness**: Agent orchestration runs in the dedicated, horizontally scalable **`vernier-harness`** service engineered around **7 explicit pillars**: Agent Loop, Context Management, Tools, Memory, Permission, Verification, and Hermes-style Self-Learning.
3. **Zero-Trust Secret Isolation (Core LLM Gateway)**: Neither `vernier-harness` nor `vernier-sandbox` holds `OMNI_BI_MASTER_KEY`, `INTERNAL_JWT_SECRET`, S3 credentials, or decrypted LLM provider keys. Under `LLM_GATEWAY_MODE=core` (default in Compose and Helm), Harness calls Core `POST /internal/v1/llm/chat`, where Core decrypts keys from `llm_providers`, enforces SSRF checks (`ALLOW_PRIVATE_LLM_HOSTS`), translates Anthropic/Gemini formats, and computes USD cost server-side.
4. **Runtime-Updatable Universal Skills & Live Settings (Zero-Restart, Sandboxed)**: Any **Claude Code plugin** (`.claude-plugin/plugin.json`) or **`agentskills.io` / Hermes skill** (`SKILL.md`) and any DB-backed limit/provider update propagates live across replicas via Redis Pub/Sub (`vernier:control:plugins:reloaded`, `vernier:control:settings:updated` + `30s` safety poll)—with all executable plugin code isolated inside **`vernier-sandbox`**.

---

## 2. Distributed System Topology

```mermaid
flowchart TB
    ING["Ingress / TLS Gateway"] --> WEB["Web Workbench (React 19 SPA)"]
    ING --> CORE["vernier-core (Stateless API + Data/Security/LLM Gateway)"]

    HARN["vernier-harness (7-Pillar Agent Runtime)"] -->|"HTTP /internal/v1/* (12 routes, JWT + ServiceAuth)"| CORE
    CORE -->|"POST /internal/v1/llm/chat -> Provider APIs"| LLM["OpenRouter / OpenAI / Anthropic / Gemini / Ollama"]
    CORE -->|"Enqueue jobs / Read events"| BUS["Redis (Streams + Pub/Sub SSE & Reload)"]
    HARN <-->|"Claim jobs / Events / skills & settings reload"| BUS

    CORE -->|"Metadata, Reports, Ontology, RBAC, Settings, Providers"| PG["PostgreSQL 17 + pgvector (62 logical tables)"]
    HARN <-->|"Checkpoints, Memory, Skill Index, Batches"| PG

    CORE -->|"Bronze Blobs + Silver Parquet + Plugin Bundles"| S3["Object Store (MinIO Local / S3 or GCS Prod)"]
    CORE -->|"Lock-free :memory: DuckDB over Parquet"| S3

    HARN -->|"Tier B Scripts / Hooks / Bash (Zero Secrets)"| SBX["vernier-sandbox (Warm gVisor Sandbox Pool)"]
    HARN -->|"Tier C Scoped MCP"| MCP["MCP Gateway / Sidecars"]

    BUS -->|"bulk_ingest (Redis) + pipeline_sync / dlq_replay / watch_eval (PG worker_jobs)"| WRK["vernier-worker (Data & Watch Worker)"]
    WRK --> PG
    WRK --> S3
```

### Runtime Services & Responsibilities

| Service / Workload | K8s Kind | Scaling | Primary Responsibilities |
| :--- | :--- | :--- | :--- |
| **`vernier-core`** | `Deployment` | Horizontal (`replicas >= 2`) | External `/v1/*` REST API (incl. 7-section Settings workspace APIs), `/internal/v1/*` (12 routes incl. `POST /internal/v1/llm/chat` zero-trust LLM Gateway), SSE fan-out, `web/dist` SPA, Auth/RBAC/Secrets/Audit, Medallion ingestion, lock-free `:memory:` DuckDB, Public Acquisition, Plugin Registry & Importer, Living Reports & Ontology storage. |
| **`vernier-harness`** | `Deployment` | Horizontal (HPA on queue depth / CPU) | 7-pillar Agent Runtime: checkpointed state-machine loop, 5-layer grounded prompt + `<untrusted_data>` quarantine, `CoreGatewayHarnessLLM` (`LLM_GATEWAY_MODE=core`), Tool Router + Claude Code alias mapper, Hermes-style bounded Memory, Zero-Trust Permission Gate, Pre-commit Verifier, Reflector self-learning worker, hot-reloading Skill Registry, and `30s`-backed Settings reload. |
| **`vernier-sandbox`** | `Deployment` (Warm Pool) | Horizontal (HPA on active slots) | Ephemeral, gVisor-isolated (`runtimeClassName: gvisor` in prod) execution of Tier B plugin `scripts/`, `hooks/hooks.json`, and `Bash`/`Read`/`Write`/`Edit`/`Grep`/`Glob` aliases. Zero secrets, read-only rootfs, default-deny `NetworkPolicy`. |
| **`vernier-worker`** | `Deployment` | Horizontal | Asynchronous data-plane jobs: `pipeline_sync`, `dlq_replay`, scheduled cron `watch_eval` (via `worker_jobs` `FOR UPDATE SKIP LOCKED`), and `bulk_ingest` batches (via Redis Stream `vernier:jobs:worker`). |
| **Backing Infrastructure** | `StatefulSet` / Managed | HA / Managed in Prod | **PostgreSQL 17 + `pgvector`** (62 logical tables at `schema_version = 14`), **S3 / MinIO / GCS** (Bronze blobs, Silver Parquet, immutable plugin tarballs), **Redis** (AOF Streams + Pub/Sub SSE, `vernier:control:plugins:reloaded`, `vernier:control:settings:updated`). |
| **Optional Profiles** | `Deployment` | Toggleable in Helm | `searxng` (public web search), `docling-serve` (PDF/DOCX parsing), `n8n` (external workflow automation). |

---

## 3. What Remains Immutable in `vernier-core`

All existing v1.2 core guarantees stay inside `vernier-core` behind clean protocol interfaces (`src/omni_bi/store/base.py`):

1. **Medallion Pipeline (`pipeline/medallion.py`, `quality.py`, `dlq.py`)**: Raw files land immutably in Bronze (`S3BlobStore` in K8s / `LocalBlobStore` in dev), validate through Pandera quality gates, quarantine bad rows to the DLQ without overwriting active snapshots, and write immutable Silver Parquet snapshots atomically.
2. **Sandboxed `:memory:` DuckDB (`store/duckdb_store.py`, `sql_guard.py`)**: Every analytical query opens a fresh `:memory:` DuckDB connection with `memory_limit`, `threads`, `allowed_paths` (or scoped presigned/local cached S3 Parquet), `enable_external_access=false`, and `lock_configuration=true` after passing `validate_readonly_sql()` (23 forbidden keywords + single `StatementType.SELECT` AST check).
3. **SSRF-Safe Public Acquisition (`net/`)**: `SafeFetcher` validates DNS and blocks private/loopback/link-local IPs on every redirect hop; `PoliteHttp` enforces `robots.txt` and crawl delays; `AcquisitionPipeline` records `BlockedSource` on paywalls/403/429 without falling back to Playwright.
4. **Knowledge & BI Artifacts**: Projects, Semantic Layer (`semantic_entries`), Living Reports (`reports/synthesizer.py`, `patcher.py`, `block_matcher.py`), Ontology Graph (`ontology/`), Decisions, and Auto-Digests.
5. **Security & Governance (`security/`, `telemetry_usage.py`)**: `local` (Argon2id + HMAC cookie), `forward_auth` (CIDR-validated proxy headers), and `oidc` (PKCE + JWKS); hierarchical RBAC (`viewer < analyst < approver < admin`); Fernet-encrypted secrets (`OMNI_BI_MASTER_KEY` stays strictly in `vernier-core` and `vernier-worker`, never in `vernier-harness` or `vernier-sandbox`); immutable audit log; and monthly per-project token budgets.

### Coexistence & Consolidation Status (v2.1 Reality)

- **Skills Catalog Projection (Not Replaced Yet):** `ResearchPack` (`research_packs`), `Playbook` (`playbooks`), and `AdaptationRecord` (`adaptations`) coexist with runtime `plugins` and `skills` (`SKILL.md`). `src/omni_bi/plugins/builtin_skills.py` projects enabled `ResearchPack`s read-only into the unified Skills Catalog UI (`GET /v1/skills/catalog`).
- **Dual-Backend Storage:** `MetadataStore` runs `PostgresStore` (21 mixins, `asyncpg` + `pgvector` + `tsvector`) by default alongside test-only `SQLiteStore`; `BlobStore` runs `S3BlobStore` alongside test-only `LocalBlobStore`.
- **Stateless Core & Live DB Config:** In-memory `EventBus` and task maps live in Redis + Postgres so `vernier-core` scales horizontally. Operational limits (`max_steps`, `max_tool_calls`, `max_tokens_per_run`, `wall_clock_seconds`, `llm_timeout_seconds`, `sandbox_timeout_seconds`, `allow_user_model_override`, monthly token/USD quotas) and LLM provider configs live strictly in `runtime_settings` and `llm_providers` (with `openrouter` / `openrouter/free` and `ollama-local` / `nomic-embed-text` auto-seeded idempotently at startup).
- **Database Cleanup & Staged Consolidations (`schema_version = 14`, 62 logical tables):**
  - *Completed (`0012_drop_legacy_v01_entities`):* Dropped dead v0.1 global graph tables `entities` and `edges` (60 Alembic tables + Postgres-only `document_chunks` + SQLite-only `document_chunks_vec` plus 4 `sqlite-vec` shadow tables).
  - *Active & Ready for Phase 3 (`0011`):* `runtime_settings`, `llm_providers`, and 4 new `local_users` quota/preference columns are active; `report_blueprints` and `report_version_diffs` have schema tables ready with zero runtime CRUD yet.
  - *Active (not redundant):* `encrypted_secrets` is actively used by `auth.py`, `notify.py`, and `trigger_workflow.py` for Fernet-encrypted connector/Apprise/webhook secrets.
  - *Deferred / staged consolidations:* (a) 9 manual investigation/transform tables (`canonical_entities`, `project_entities`, `entity_links`, `statements`, `canvas_nodes`, `resolution_judgements`, `transform_jobs`, `transform_job_events`, `transform_cache`) remain until parity gaps with `ontology_nodes`/`ontology_edges` + `batch_jobs` (incl. `bulk_transform` `501`) are closed; (b) `project_memory`, `project_memory_fts`, `project_memory_hits`, and `runs.messages_json` (used by `HARNESS_MODE=inprocess` tests) remain staged; (c) `playbooks`, `workspace_settings`, and `worker_jobs` remain active pending future consolidation.

---

## 4. The 7-Pillar Harness (`vernier-harness`)

`vernier-harness` is a stateless, horizontally scalable Python service built around seven composable pillars:

```mermaid
flowchart LR
    LOOP["1. Checkpointed Agent Loop"] --> CTX["2. Frozen-Prefix Context"]
    CTX --> MEM["4. Bounded + Episodic Memory"]
    LOOP --> PERM["5. Zero-Trust Permission Gate"]
    PERM -->|"ALLOW"| TOOLS["3. Tool Router + Skill Runtime"]
    PERM -->|"ASK (HITL)"| WAIT["Persist State & Yield Slot"]
    TOOLS --> VER["6. Pre-Commit Verifier"]
    VER --> COMMIT["Commit Report, Views, Ontology"]
    COMMIT -.->|"Async verified traces"| LEARN["7. Hermes-Style Reflector"]
```

1. **Agent Loop (`loop.py`)**: Deterministic state machine (`INIT -> ROUTE -> CONTEXT -> THINK -> GATE -> ACT -> VERIFY -> COMMIT`) enforcing live DB `RuntimeLimitsConfig` (`override_keys` for `max_tokens` capped by `RunJob.monthly_remaining_tokens`), wall-clock timeout, and per-step checkpointing to Postgres before advancing.
2. **Context Management (`prompts.py`, `context.py`)**: 5-layer grounded prompt split into two system messages for cache hits:
   - **Slot 0 (cacheable, `_cache_breakpoint: True`):** *Layer 0 Constitution* (7 non-negotiable invariants) + *Layer 1 Workspace & Evidence Snapshot* (`project_name`, `DEPLOYMENT_MODE`, datasets, documents, semantic metrics) + *Layer 2 Active Living Brief Blueprint / Report Outline*.
   - **Slot 1 (progressive disclosure + dynamic tail):** *Layer 3 Active Research Pack & Level-0 Skills* + *Layer 4 Frozen `USER.md` (`≤ 1,375` chars) / `MEMORY.md` (`≤ 2,200` chars) & Active Model/Run Constraints*.
   - Core's `llm_gateway.py` translates `_cache_breakpoint` to Anthropic `cache_control: {"type": "ephemeral"}` and strips internal `_` markers for other providers.
3. **Tools & Core LLM Gateway (`tools.py`, `llm.py`, `llm_gateway.py`)**: Unified `ToolRouter` combining Core RPC tools (`duckdb_sql`, `doc_search`, `lookup_semantic`, `web_search`, `web_fetch`, `create_view`, `record_decision`), Progressive-Disclosure Skill tools (`load_skill`, `read_skill_file`, `run_skill_script`), `delegate_subagent` (`max_depth=1`), Dynamic MCP tools, and Claude Code tool aliases (`Bash`/`Read`/`Write`/`Edit`/`Grep`/`Glob` -> Sandbox Pool). External tool outputs are quarantined inside `<untrusted_data>` tags with `escape_untrusted_tags()`. Model completions route through `CoreGatewayHarnessLLM` → `POST /internal/v1/llm/chat` by default (`LLM_GATEWAY_MODE=core`).
4. **Memory (`memory.py`, `pg_store.py`)**: Postgres-backed Hermes-style memory hierarchy:
   - *Bounded Working Memory*: Character-capped `agent_memory` (`project` `≤ 2,500` chars in Harness config / `2,200` prompt tag, `user` `≤ 1,375` chars) frozen at run start with optimistic CAS versioning.
   - *Episodic Memory*: `tsvector` + `pgvector` search over historical runs and decisions.
   - *Structured Memory*: Live queries into Vernier's Semantic Layer and Ontology Graph.
5. **Permission**: Zero-trust `PermissionGate` verifying the signed `PrincipalContext` JWT minted by Core. Evaluates `ALLOW` / `ASK` (HITL approval bound to SHA-256 `args_digest`) / `DENY` (RBAC, `access.yaml` lockouts, skill `allowed-tools` intersection, budget cap).
6. **Verification**: Mandatory pre-commit gate running citation grounding (`observed_ids`), mandatory `ViewSpec` fallback (`AutoVisualizer`), `ReportPatch` schema validation, and optional `fast`-tier numerical faithfulness checks.
7. **Self-Learning (Hermes Loop + Governance)**: An async `Reflector` consumer analyzes verified execution traces (SQL recoveries, repeated multi-step workflows, user rejections—never untrusted web/doc text) and authors standard `SKILL.md` drafts (`origin="learned"`, `status="draft"`). Approvers review diffs and promote drafts to `active`, triggering instant cluster-wide hot-reload.

---

## 5. Runtime Universal Plugin & Skill Engine

Vernier accepts any published **Claude Code plugin** or **`agentskills.io` / Hermes skill** at runtime via `POST /v1/plugins/install` (GitHub/marketplace URL, `.zip` upload, or skill slug) with **zero pod restarts**:

- **Trust Tiers**:
  - **Tier A (Declarative)**: `SKILL.md`, `references/`, `assets/`, `commands/*.md`, `agents/*.md`. Validated, stored as an immutable SHA-256 tarball in S3/MinIO, indexed in Postgres, and broadcast via Redis Pub/Sub `vernier:control:plugins:reloaded`.
  - **Tier B (Sandboxed Code)**: `scripts/*` and `hooks/hooks.json`. Requires Admin approval; executed exclusively inside `vernier-sandbox` (gVisor) with `${CLAUDE_PLUGIN_ROOT}` and `${CLAUDE_SKILL_DIR}` mounted read-only.
  - **Tier C (MCP Servers)**: `.mcp.json` entries. Remote HTTP/SSE servers require Admin approval and SSRF allowlisting; stdio MCP servers run inside isolated sandbox/sidecar pods.
- **Deterministic Pinning**: In-flight runs stay pinned to the `bundle_sha256` active at `INIT`; new runs immediately load the updated catalog.

---

## 6. Distributed Execution & Fault Tolerance

- **Durable Job Queues**: `vernier-core` persists `Job` / `BatchJob` records in Postgres with `idempotency_key` and publishes dispatch entries to Redis Streams (`vernier:jobs:harness:run`, `vernier:jobs:harness:batch`, `vernier:jobs:worker`).
- **Crash-Proof Step Checkpointing**: Harness pods renew a 30s lease while executing. If a pod is `OOMKilled` or evicted during a rolling deploy, another Harness pod reclaims the pending stream entry via `XAUTOCLAIM` and resumes from the last committed `run_checkpoints` row—**zero lost context, zero lost memory**.
- **Bulk Fan-Out & Isolation**: Bulk tasks (e.g., 200-file ingestion or 50-entity research sweeps) create a parent `BatchJob` that fans out `N` child `SubJob`s with per-project concurrency caps (`max_in_flight`), per-item exponential backoff, and a DLQ so one failing item never aborts the batch.
- **Multi-Replica SSE**: Harness publishes `RunEvent` rows to Postgres (monotonic `seq`) and Redis Pub/Sub `vernier:events:run:<run_id>`. Any `vernier-core` replica streams live SSE to browsers with gapless `Last-Event-ID` replay.

---

## 7. Security Boundaries (Defense in Depth)

| Layer | Enforcement Mechanism |
| :--- | :--- |
| **Cluster Network** | Kubernetes `NetworkPolicy`: default-deny ingress/egress. Only `vernier-core` (acquisition) and approved LLM/MCP egress gateways reach public internet; `vernier-sandbox` has zero cluster or internet access by default. |
| **Pod Isolation** | PSS `restricted`: `runAsNonRoot: true`, `readOnlyRootFilesystem: true`, `capabilities.drop: ["ALL"]`, `automountServiceAccountToken: false` on Harness & Sandbox pods. `runtimeClassName: gvisor` on `vernier-sandbox`. |
| **Secrets Separation** | `OMNI_BI_MASTER_KEY`, S3 credentials, `INTERNAL_JWT_SECRET`, and decrypted LLM provider API keys live **only** in `vernier-core` (and `OMNI_BI_MASTER_KEY`/S3 in `vernier-worker`). Under `LLM_GATEWAY_MODE=core`, `vernier-harness` holds only DB/Redis URLs and `INTERNAL_SERVICE_TOKEN` (no LLM API keys). `vernier-sandbox` holds **zero secrets**. |
| **Prompt Injection Defense** | External tool results are wrapped inside `<untrusted_data>` tags with breakout-tag escaping (`escape_untrusted_tags()`), never enter `Reflector` self-learning inputs, cannot execute SQL DDL/DML (`sql_guard`), cannot fabricate citations (`observed_ids`), and cannot trigger side effects without HITL `args_digest` verification. |
| **Admin Governance (`SettingsWorkspace`)** | Role-gated 7-section UI (`My Preferences`, `Project Settings`, `Models & Providers`, `Limits & Budgets`, `Users & Quotas`, `Security & Skills`, `Usage & Audit Log`). `ALLOW_PRIVATE_LLM_HOSTS` gates private/loopback LLM endpoints while unconditionally blocking link-local/cloud metadata IPs (`169.254.0.0/16`, `fe80::/10`). |

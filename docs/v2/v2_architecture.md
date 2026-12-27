# ARCHITECTURE.md — Vernier (`omni-bi`) Target v2.0 Architecture

## 1. Architectural Vision

Vernier v2.0 evolves the v1.2 local-first hybrid BI platform into a **cloud-native, Kubernetes-ready distributed architecture** while preserving 100% of the v1.2 data, analytics, and security core—and keeping single-machine Docker Compose development fast and effortless.

Three design principles govern v2.0:

1. **Protect the Core**: Vernier's Medallion data pipeline (`Bronze -> Pandera -> Silver Parquet`), lock-free sandboxed `:memory:` DuckDB engine, Semantic Layer, Living Reports, Ontology Graph, SSRF-hardened Public Acquisition Pipeline, and Auth/RBAC/Audit plane remain the authoritative **Core Control & Data Plane** (`vernier-core`).
2. **Extract & Engineer the Harness**: Agent orchestration moves into a dedicated, horizontally scalable **`vernier-harness`** service engineered around **7 explicit pillars**: Agent Loop, Context Management, Tools, Memory, Permission, Verification, and Hermes-style Self-Learning.
3. **Runtime-Updatable Universal Skills & Plugins (Zero-Restart, Sandboxed)**: Any published **Claude Code plugin** (`.claude-plugin/plugin.json`) or **`agentskills.io` / Hermes skill** (`SKILL.md` + `scripts/` + `references/` + `assets/` + `commands/` + `agents/` + `hooks/` + `.mcp.json`) can be installed, updated, or rolled back at runtime across all Kubernetes replicas without restarting any pod—with all executable code isolated in an ephemeral **Warm Sandbox Pool** (`vernier-sandbox`).

---

## 2. Distributed System Topology

```mermaid
flowchart TB
    ING["Ingress / TLS Gateway"] --> WEB["Web Workbench (React 19 SPA)"]
    ING --> CORE["vernier-core (Stateless API + Data/Security Plane)"]

    CORE <-->|"gRPC/HTTP + Signed Principal JWT"| HARN["vernier-harness (7-Pillar Agent Runtime)"]
    CORE -->|"Enqueue jobs / Read events"| BUS["Redis (Streams Work Queues + Pub/Sub SSE Fan-out)"]
    HARN <-->|"Claim jobs / Publish events / Skill reload"| BUS

    CORE -->|"Metadata, Reports, Ontology, RBAC"| PG["PostgreSQL 17 + pgvector (Metadata & Memory)"]
    HARN -->|"Checkpoints, Memory, Skill Index"| PG

    CORE -->|"Bronze Blobs + Silver Parquet + Plugin Bundles"| S3["Object Store (MinIO Local / S3 Prod)"]
    CORE -->|"Lock-free :memory: DuckDB over Parquet"| S3

    HARN -->|"Tier B Scripts / Hooks / Bash"| SBX["vernier-sandbox (Warm gVisor Sandbox Pool)"]
    S3 -.->|"Read-only bundle mount"| SBX
    HARN -->|"Tier C Scoped MCP"| MCP["MCP Gateway / Sidecars"]

    BUS -->|"pipeline_sync, dlq_replay, watch_eval"| WRK["vernier-worker (Data & Watch Worker)"]
    WRK --> PG
    WRK --> S3
```

### Runtime Services & Responsibilities

| Service / Workload | K8s Kind | Scaling | Primary Responsibilities |
| :--- | :--- | :--- | :--- |
| **`vernier-core`** | `Deployment` | Horizontal (`replicas >= 2`) | External `/v1/*` REST API, SSE fan-out gateway, `web/dist` SPA, Auth/RBAC/Secrets/Audit, Medallion ingestion, lock-free `:memory:` DuckDB, Public Acquisition (SSRF/robots/cache), Plugin Registry & Importer, Living Reports & Ontology storage. |
| **`vernier-harness`** | `Deployment` | Horizontal (HPA on queue depth / CPU) | 7-pillar Agent Runtime: checkpointed state-machine loop, frozen-prefix Context Manager, Tool Router + Claude Code compatibility adapter, Hermes-style bounded Memory, Zero-Trust Permission Gate, Pre-commit Verifier, Reflector self-learning worker, and hot-reloading Level 0–2 Skill Registry. |
| **`vernier-sandbox`** | `Deployment` (Warm Pool) | Horizontal (HPA on active slots) | Ephemeral, gVisor-isolated (`runtimeClassName: gvisor`) execution of Tier B plugin `scripts/`, `hooks/hooks.json`, and `Bash`/`Read`/`Write` tool calls. Zero secrets, read-only rootfs, default-deny `NetworkPolicy`. |
| **`vernier-worker`** | `Deployment` | Horizontal | Asynchronous data-plane jobs: `pipeline_sync`, `dlq_replay`, scheduled cron `watch_eval`, and bulk ingestion batches. |
| **Backing Infrastructure** | `StatefulSet` / Managed | HA / Managed in Prod | **PostgreSQL 17 + `pgvector`** (metadata, checkpoints, memory, skills, audit), **S3 / MinIO** (Bronze blobs, Silver Parquet, immutable plugin tarballs), **Redis** (Redis Streams with AOF for durable work queues & bulk fan-out; Redis Pub/Sub for multi-replica SSE & `vernier:control:plugins:reloaded`). |
| **Optional Profiles** | `Deployment` | Toggleable in Helm | `searxng` (public web search), `docling-serve` (PDF/DOCX parsing), `n8n` (external workflow automation). |

---

## 3. What Remains Immutable in `vernier-core`

All existing v1.2 core guarantees stay inside `vernier-core` behind clean protocol interfaces (`src/omni_bi/store/base.py`):

1. **Medallion Pipeline (`pipeline/medallion.py`, `quality.py`, `dlq.py`)**: Raw files land immutably in Bronze (`S3BlobStore` in K8s / `LocalBlobStore` in dev), validate through Pandera quality gates, quarantine bad rows to the DLQ without overwriting active snapshots, and write immutable Silver Parquet snapshots atomically.
2. **Sandboxed `:memory:` DuckDB (`store/duckdb_store.py`, `sql_guard.py`)**: Every analytical query opens a fresh `:memory:` DuckDB connection with `memory_limit`, `threads`, `allowed_paths` (or scoped presigned/local cached S3 Parquet), `enable_external_access=false`, and `lock_configuration=true` after passing `validate_readonly_sql()` (23 forbidden keywords + single `StatementType.SELECT` AST check).
3. **SSRF-Safe Public Acquisition (`net/`)**: `SafeFetcher` validates DNS and blocks private/loopback/link-local IPs on every redirect hop; `PoliteHttp` enforces `robots.txt` and crawl delays; `AcquisitionPipeline` records `BlockedSource` on paywalls/403/429 without falling back to Playwright.
4. **Knowledge & BI Artifacts**: Projects, Semantic Layer (`semantic_entries`), Living Reports (`reports/synthesizer.py`, `patcher.py`, `block_matcher.py`), Ontology Graph (`ontology/`), Decisions, and Auto-Digests.
5. **Security & Governance (`security/`, `telemetry_usage.py`)**: `local` (Argon2id + HMAC cookie), `forward_auth` (CIDR-validated proxy headers), and `oidc` (PKCE + JWKS); hierarchical RBAC (`viewer < analyst < approver < admin`); Fernet-encrypted secrets (`OMNI_BI_MASTER_KEY` stays strictly in `vernier-core` and `vernier-worker`, never in `vernier-harness` or `vernier-sandbox`); immutable audit log; and monthly per-project token budgets.

### Streamlining & Consolidation in v2.0

- **Unified Skill Primitive**: `ResearchPack`, `Playbook`, and `AdaptationRecord` are unified into versioned **Skills** (`SKILL.md` + manifest). Built-in domain packs (`general`, `pharma_medicine`, `software_tech`, `finance_market`) ship as pre-installed system skills.
- **Dual-Backend Storage**: `MetadataStore` gains `PostgresStore` (`asyncpg` + `pgvector` + `tsvector`) alongside `SQLiteStore` (local dev profile); `BlobStore` gains `S3BlobStore` alongside `LocalBlobStore`.
- **Stateless Core**: In-memory `EventBus` and `app.state` task maps move to Redis (Streams + Pub/Sub) + Postgres so `vernier-core` runs safely at `replicas >= 2`.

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

1. **Agent Loop**: Deterministic state machine (`INIT -> ROUTE -> CONTEXT -> THINK -> GATE -> ACT -> VERIFY -> COMMIT`) enforcing `max_steps`, `max_tool_calls`, wall-clock timeout, and token budget from live runtime config. Every step and tool result is checkpointed to Postgres before advancing.
2. **Context Management**: Frozen-prefix prompt layout maximizing provider prompt-cache hits: `[System Policy] -> [Frozen Memory Snapshot] -> [Level-0 Skill Catalog] -> [Tier-1 Project Intelligence] -> [Tier-2 Compressed Thread + Recent 3 Turns] -> [Tier-3 Turn Evidence]`.
3. **Tools**: Unified `ToolRouter` combining Core Data RPC tools (`duckdb_sql`, `doc_search`, `lookup_semantic`, `web_search`, `web_fetch`, `create_view`, `record_decision`), Progressive-Disclosure Skill tools (`load_skill`, `read_skill_file`, `run_skill_script`), Dynamic MCP tools, and a **Claude Code Tool Alias Mapper** (`Bash`/`Read`/`Write`/`Grep` -> Sandbox Pool; `WebSearch`/`WebFetch` -> Core Acquisition).
4. **Memory**: Postgres-backed Hermes-style memory hierarchy:
   - *Bounded Working Memory*: Character-capped `project_memory` (2,500 chars) and `user_memory` (1,500 chars) frozen at run start, mutated via `memory_update(add|replace|remove)`.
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
| **Secrets Separation** | `OMNI_BI_MASTER_KEY` and connector credentials live only in `vernier-core` and `vernier-worker`. `vernier-harness` holds only LLM keys and internal service signing keys. `vernier-sandbox` holds **zero secrets**. |
| **Prompt Injection Defense** | Untrusted web/doc content is strictly delimited, never enters `Reflector` self-learning inputs, cannot execute SQL DDL/DML (`sql_guard`), cannot fabricate citations (`observed_ids`), and cannot trigger side effects without HITL `args_digest` verification. |

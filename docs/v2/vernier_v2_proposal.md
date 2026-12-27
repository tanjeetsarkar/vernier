# Vernier v2.0 — Architecture & Harness Engineering Proposal (RFC-001)

**Status:** Proposed for Implementation  
**Target Codebase:** `tanjeetsarkar/vernier` (package `omni-bi`, v1.2 baseline commit `5ece7ad`)  
**Target Runtime:** Docker (local dev) -> Kubernetes (`kind` local cluster) -> Production Kubernetes via Helm  
**Companion Documents:** `v2_architecture.md`, `v2_harness_k8s_spec_and_plan.md`, `vernier_v2_agent_reference.md`, `kubernetes_local_and_prod_guide.md`

---

## 1. Executive Summary

Vernier v1.2 is a capable, self-hosted agentic business intelligence platform built on FastAPI, DuckDB, SQLite (`WAL` + `FTS5` + `sqlite-vec`), Living Reports, Ontology, and a React 19 SPA. Its core data and analytics engine works reliably and satisfies its intended BI workflows. However, v1.2 is architected as a single-host, two-process Docker Compose stack (`vernier-api` + `vernier-worker`) backed by a local SQLite file and local disk Parquet files, with an in-process agent loop tightly coupled to the API and worker processes.

This proposal defines **Vernier v2.0**: a streamlined, horizontally scalable, Kubernetes-native architecture that preserves every proven Core capability while introducing three foundational upgrades:

1. **Decoupled 7-Pillar Harness Service (`vernier-harness`)**: Extracts agent orchestration into an independent stateless service implementing a checkpointed Agent Loop, frozen-prefix Context Management, Tool Routing, Hermes-style bounded Memory, Zero-Trust Permissions, Pre-Commit Verification, and Verified-Trace Self-Learning.
2. **Universal Runtime Skill & Plugin Engine (`vernier-sandbox`)**: Enables operators and users to install, upgrade, or disable any published **Claude Code plugin** (`.claude-plugin/plugin.json`, `skills/`, `commands/`, `agents/`, `hooks/`, `.mcp.json`) or **`agentskills.io` / Hermes skill** (`SKILL.md` + `scripts/` + `references/`) at runtime with **zero pod restarts**, isolating untrusted code inside a warm **gVisor** sandbox pool.
3. **Fault-Tolerant Distributed Execution**: Replaces single-host SQLite polling and local disk storage with **PostgreSQL (`asyncpg` + `pgvector`)**, **S3/MinIO object storage**, and **Redis** (**Redis Streams** + **Pub/Sub**) work queues so bulk analytical jobs scale horizontally across Kubernetes pods without losing context, memory, or intermediate progress on pod eviction.

---

## 2. Ground-Truth Audit of v1.2 (Why v2.0 Is Needed)

A direct code audit of the v1.2 repository (`pyproject.toml` version `0.3.0`, 9 Alembic migrations `0001`–`0009`) identified specific architectural bottlenecks and codebase drift that block multi-node scaling and runtime extensibility:

| Area | Verified v1.2 State | Limitation for v2.0 Goals |
| :--- | :--- | :--- |
| **State & Metadata** | `SQLiteStore` (18 domain mixins in `sqlite_store.py`, WAL mode, `sqlite-vec`). `compose.yaml` defines a `postgres` (`pgvector:pg17`) service under profile `team`, but `src/` has zero references to PostgreSQL. | Single-writer file lock prevents multi-replica API/worker deployments across Kubernetes nodes. |
| **Artifact Storage** | Immutable Silver Parquet files written to local filesystem (`data/silver/<dataset_id>/<snapshot_id>.parquet`). | Local volumes cannot be shared lock-free across stateless pods without expensive RWX storage or object storage. |
| **Agent Loop & Planning** | `RunEngine` runs in-process with an unbounded `while True:` loop (`config/agents.yaml` `max_steps` is not enforced); `ResearchPlanner` (`harness/research_planner.py`, 635L) is unit-tested only and unwired from `RunEngine`. | Long-running or bulk runs die on process restart, lose intermediate step state, and lack bounded step budgets. |
| **LLM Timeouts** | `config/llm.yaml` configures `timeouts.llm_seconds: 12000`. | Excessively long single-call timeout masks hung provider connections and stalls worker slots. |
| **Skills & Plugins** | Static Python plugins loaded at process startup. | Adding or updating a skill requires code changes, image rebuilds, and process restarts; incompatible with Claude Code / `agentskills.io` ecosystems. |
| **Isolation Boundary** | Agent orchestration, tool execution, Fernet secret decryption, and DuckDB queries share process memory. | Executing third-party skill scripts or MCP servers in-process would expose master keys, DB credentials, and internal networks. |

---

## 3. Core Invariants: What Must Not Change

Vernier's core BI engine is battle-tested and remains the single source of truth for data, analytics, security, and reporting. In v2.0, **`vernier-core`** retains exclusive ownership of:

1. **Medallion Data Pipeline**: `dlt` ingestion, `pandera` schema validation, `pyarrow` immutable Silver Parquet snapshots, and lineage tracking.
2. **Lock-Free Analytics Engine**: Ephemeral `:memory:` `DuckDBAnalyticsStore` per query over Silver Parquet with `allowed_paths`, `enable_external_access=false`, `lock_configuration=true`, and `sql_guard.py` (23 forbidden keywords + single `StatementType.SELECT` AST check).
3. **Semantic Layer & Ontology**: Metric definitions, business terms, entity relationships, and knowledge graph queries.
4. **Living Reports**: Structured report authoring and `block_matcher.py` incremental refresh semantics.
5. **SSRF-Safe Public Acquisition**: `AcquisitionPipeline` for external web/document fetching (SearXNG, Docling, HTTP fetch with private-IP/metadata egress blocks).
6. **Security, Identity & Audit**: Argon2id password hashing, JWT authentication, RBAC (`viewer`, `analyst`, `approver`, `admin`), Fernet-encrypted secrets store, per-user/org budgets, and immutable audit logs.
7. **Public API & Web UI**: Versioned `/v1/*` REST/SSE API surface and the React 19 + Vite 8 + Tailwind v4 SPA (`web/src/`).

`vernier-harness` and `vernier-sandbox` **never** hold database credentials to Core's secrets tables, **never** hold the Fernet master key, and **never** connect directly to external user databases. All data access flows through Core's authenticated `/internal/v1/*` RPC endpoints using a per-request, short-lived `X-Vernier-Principal` JWT.

---

## 4. Architectural Decision Records (ADRs)

### ADR-001: Separate `vernier-harness` Service vs. In-Process Library
- **Decision**: Deploy `vernier-harness` as an independent Kubernetes `Deployment` communicating with `vernier-core` over internal HTTP/JSON RPC and Redis (Streams + Pub/Sub).
- **Rationale**: Decouples LLM/agent iteration velocity, memory footprint, and horizontal autoscaling (scaled on Redis Streams consumer-group lag) from Core's low-latency API and DuckDB analytical workloads. Enables zero-downtime Harness upgrades and hot-reloading of skills without touching Core.
- **Trade-off**: Introduces an internal network hop (~1–3 ms in-cluster) and requires explicit typed contracts (`vernier_contracts`).

### ADR-002: PostgreSQL (`pgvector`) + S3/MinIO + Redis Streams/Pub/Sub (with Local Fallback)
- **Decision**: Introduce storage and bus interfaces (`MetadataStore`, `BlobStore`, `EventBus`) with production implementations on **PostgreSQL 17 + `pgvector`** (`asyncpg`), **S3-compatible object storage** (MinIO locally, AWS S3/GCS in cloud), and **Redis** (**Redis Streams** for durable work queues + **Redis Pub/Sub** for real-time fan-out). Retain `SQLiteStore` + local filesystem + in-memory bus for zero-dependency single-node dev/testing.
- **Rationale**: Eliminates SQLite write contention and local-disk affinity while keeping operational complexity low and leveraging ubiquitous managed cloud offerings (ElastiCache, Memorystore, Azure Cache for Redis). Redis Streams (`XGROUP` / `XREADGROUP` / `XACK` / `XAUTOCLAIM` with AOF persistence) provide durable consumer-group work queues and dead-letter handling, while Redis Pub/Sub provides sub-millisecond SSE fan-out and control channels (`vernier:control:plugins:reloaded`) in a single service.

### ADR-003: 7-Pillar Harness with Hermes-Style Memory & Self-Learning
- **Decision**: Structure `vernier-harness` around 7 explicit pillars:
  1. **Agent Loop**: Checkpointed finite state machine (`PENDING -> PLANNING -> ACTING -> VERIFYING -> WAITING_APPROVAL -> COMPLETED/FAILED`) with strict `max_steps`, token, and wall-clock budgets enforced per run.
  2. **Context Management**: Frozen-prefix prompt assembly (system prompt + bounded memory snapshot + L0 skill catalog pinned at run start for prompt-cache hit rate) plus deterministic compaction of old tool turns.
  3. **Tools**: Unified `ToolRouter` bridging Core `/internal/v1/*` RPC tools, Sandbox execution tools, and MCP tools, with automatic **Claude Code tool-name alias mapping** (`WebSearch`/`WebFetch` -> Core `AcquisitionPipeline`; `Bash`/`Read`/`Write`/`Grep`/`Glob` -> `vernier-sandbox`).
  4. **Memory**: Postgres-backed Hermes-style bounded memory (`agent_memory` with strict character caps: `MEMORY.md` <= 2,200 chars, `USER.md` <= 1,375 chars) plus episodic semantic recall via `pgvector` over past verified runs.
  5. **Permission**: Zero-Trust `PermissionGate` evaluating RBAC role, plugin tier, tool `allowed-tools` scope, and Human-in-the-Loop (HITL) approval gates bound to a **SHA-256 `args_digest`** to prevent parameter tampering between approval and execution.
  6. **Verification**: Pre-commit `Verifier` validating SQL lineage, citation presence, schema conformance, and Living Report block invariants before any final answer or report mutation is committed.
  7. **Self-Learning**: Hermes-style `Reflector` job that inspects **only verified execution traces** (never raw untrusted web HTML or unverified tool stdout), drafts reusable `SKILL.md` proposals, and queues them in `draft` status until an `approver` or `admin` promotes them.

### ADR-004: Universal Runtime Plugin Engine & Warm gVisor Sandbox Pool
- **Decision**: Support runtime installation of both **Claude Code plugins** (`.claude-plugin/plugin.json`) and **`agentskills.io` / Hermes skills** (`SKILL.md`) via `POST /v1/plugins/install` (Git URL, marketplace repo, `.zip`, or slug). Classify every package into three trust tiers:
  - **Tier A (Declarative)**: Markdown skills, prompts, commands, subagent definitions, and static reference docs. Executed in Harness with zero code execution.
  - **Tier B (Executable Scripts & Hooks)**: Packages containing `scripts/` or `hooks/hooks.json`. Executed strictly inside a warm pool of **gVisor (`runsc`)** isolated pods (`vernier-sandbox`) with read-only `${CLAUDE_PLUGIN_ROOT}` mount, ephemeral `/workspace`, zero secrets, non-root UID, and default-deny Kubernetes `NetworkPolicy`.
  - **Tier C (External MCP Servers)**: Packages declaring `.mcp.json`. Routed through a scoped MCP gateway/sidecar with explicit admin allowlisting, egress policy, and credential injection via Core's secrets vault (never exposed to the LLM).
- **Hot-Reload Without Restarts**: Installed bundles are hashed (`bundle_sha256`), uploaded to S3/MinIO, recorded in Postgres, and broadcast via Redis Pub/Sub `vernier:control:plugins:reloaded`. All Harness pods refresh their in-memory L0 index immediately while **pinning in-flight runs** to the `bundle_sha256` active when the run started.

### ADR-005: Checkpointed Bulk Execution Strategy
- **Decision**: Bulk tasks (e.g., refreshing 50 Living Reports or running 100 anomaly investigations) are decomposed by Core into a `batch_id` parent with child `run_id` messages published to the Redis Stream `vernier:jobs:harness:run` (and `vernier:jobs:harness:batch`). Each Harness pod checkpoints every completed step to `run_checkpoints` in Postgres.
- **Rationale**: If a pod is OOM-killed, spot-preempted, or rolled during a Helm upgrade, the unacknowledged stream entry remains in the Pending Entries List (PEL) and another Harness pod reclaims it via `XAUTOCLAIM` after the idle threshold (or immediately on graceful `SIGTERM` handoff), resuming from the last committed `step_index` with full context and memory intact.

---

## 5. High-Level Target Topology

```mermaid
flowchart TB
    User["User / React 19 SPA"] --> Ingress["K8s Ingress / Gateway"]
    Ingress --> Core["vernier-core (Deployment)\nAPI, Auth, Medallion, DuckDB, Reports, Ontology"]

    Core <-->|"Metadata + pgvector"| PG[("PostgreSQL 17\n+ pgvector")]
    Core <-->|"Silver Parquet + Bundles"| S3[("S3 / MinIO")]
    Core -->|"Dispatch Runs + Control"| REDIS["Redis (Streams + Pub/Sub)"]

    REDIS -->|"Stream: vernier:jobs:harness:*"| Harness["vernier-harness (Deployment)\n7-Pillar Agent Orchestrator"]
    Harness <-->|"Checkpoints + Memory"| PG
    Harness <-->|"Bundles + Artifacts"| S3
    Harness -->|"Authenticated /internal/v1/* RPC\n(X-Vernier-Principal JWT)"| Core

    Harness -->|"Tier B Scripts / Hooks"| Sandbox["vernier-sandbox (Warm Pool)\ngVisor RuntimeClass, Zero Secrets, Deny-All NetPol"]
    Harness -->|"Tier C MCP"| MCP["MCP Gateway (Allowlisted Egress)"]
```

---

## 6. Security Threat Model & Defense-in-Depth

| Threat Vector | Attack Scenario | v2.0 Mitigation |
| :--- | :--- | :--- |
| **Malicious Skill Script (Tier B)** | Installed community skill attempts to read env vars, query Postgres, or exfiltrate `/workspace` over HTTP. | Runs in `vernier-sandbox` with `RuntimeClass: gvisor`, zero secret env vars, read-only rootfs, non-root user, dropped Linux capabilities, and default-deny `NetworkPolicy`. |
| **Prompt Injection -> Self-Learning Poisoning** | Untrusted web page injects instructions telling the agent to save a backdoored skill. | `Reflector` only reads verified execution traces (structured SQL/tool outputs), never raw web HTML; generated `SKILL.md` enters `draft` status and requires `approver`/`admin` review before activation. |
| **HITL Approval Bypass (TOCTOU)** | Agent alters tool arguments after a user approves a sensitive action. | `PermissionGate` computes `args_digest = SHA256(canonical_json(args))` at request time and re-verifies the exact digest at execution time. |
| **SSRF via Skill WebFetch** | Skill calls `WebFetch` targeting `http://169.254.169.254` or internal K8s ClusterIPs. | `WebFetch` and `WebSearch` are aliased to Core's `AcquisitionPipeline`, which enforces DNS-resolution private-IP blocking and URL allow/deny policies. |
| **Cross-Tenant Memory Leakage** | User A's bounded `USER.md` or episodic recall bleeds into User B's run. | All `agent_memory` and `run_checkpoints` rows are strictly keyed by `(org_id, user_id)` and filtered using verified `X-Vernier-Principal` JWT claims. |
| **Secret Exposure in Logs/Traces** | API keys or DB passwords leak into LLM context or checkpoint JSONB. | Core owns Fernet decryption; secrets never cross into Harness or Sandbox. Structured log scrubber strips bearer tokens and high-entropy keys. |

---

## 7. Migration Strategy & Backward Compatibility

1. **Dual-Backend Continuity**: Existing v1.2 single-host Docker Compose users continue working via `STORE_BACKEND=sqlite` and `BLOB_BACKEND=local`. Kubernetes/Helm deployments default to `postgres`, `s3`, and `redis`.
2. **Database Migration**: Alembic Migration `0010` adds v2.0 tables (`run_checkpoints`, `agent_memory`, `plugin_registry`, `plugin_bundles`, `skill_drafts`, `approval_requests`, `batch_jobs`) using Postgres-compatible DDL (with JSONB and `pgvector` embeddings). A CLI command `omni-bi migrate-sqlite-to-pg` exports v1.2 SQLite tables into PostgreSQL cleanly.
3. **Phased Cutover**: A feature flag `HARNESS_MODE=inprocess|remote` allows running `vernier-core` against the new `vernier-harness` service in staging/canary before deprecating the legacy in-process `RunEngine`.

---

## 8. Success Criteria & Target SLAs

| Metric | Target | Verification Method |
| :--- | :--- | :--- |
| **Runtime Skill Hot-Reload** | `< 2 seconds` across all Harness replicas, zero pod restarts, zero dropped in-flight runs. | Integration test installing a Claude Code plugin while 10 runs are mid-execution. |
| **Checkpoint Resume Fidelity** | `100%` of in-flight bulk runs resume from `last_step_index` after `kubectl delete pod` chaos test. | Chaos test killing 1 of 3 Harness pods during a 50-run batch. |
| **Sandbox Escape / Egress Test** | `0` outbound connections from Tier B script; `0` secrets readable in `/proc/self/environ`. | Automated security test suite running hostile probe scripts in `kind`. |
| **Core Regression** | `100%` of existing v1.2 Core unit & API tests pass unchanged. | CI gate running existing `pytest` suite against both SQLite and Postgres backends. |
| **Local-to-Prod Parity** | Single Helm chart (`charts/vernier`) deploys cleanly on local `kind` (`values-local.yaml`) and cloud K8s (`values-prod.yaml`). | `helm lint`, `helm template`, and `helm test` in CI. |

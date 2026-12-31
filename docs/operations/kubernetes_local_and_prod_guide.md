# Vernier v2.0 / v2.1 — Complete Kubernetes Guide (Local `kind`, Debugging, Env Vars & GCP GKE)

This guide is the hands-on manual for running, configuring, debugging, stopping, and operating **Vernier v2.0 / v2.1** (`vernier-core`, `vernier-harness`, `vernier-sandbox`, and `vernier-worker`) on **local Kubernetes (`kind`)** and **production Kubernetes (including GCP GKE)** using **Helm v4**.

> **As-built chart & images:** This guide matches the live repository exactly:
> - Images: `Dockerfile` (`vernier/core`), `Dockerfile.harness` (`vernier/harness`), `Dockerfile.sandbox` (`vernier/sandbox`).
> - Umbrella chart: `charts/vernier/` (`values.yaml`, `values-local.yaml`, `values-prod.yaml`).
> - Automation: `deploy/kind/kind-config.yaml`, **unified Python CLI `vernier` / `omni-bi`** ([cli_guide.md](../guides/cli_guide.md)), `tests/integration/test_k8s_bulk_chaos.py`.
> - Tested with **Helm v4.3.3**, **`kind` v0.33.0**, **`kubectl` v1.38.0**, **Docker 29.10.2**.

---

## Table of Contents

1. [Why & When to Use Kubernetes, `kind`, and Helm](#1-why--when-to-use-kubernetes-kind-and-helm)
2. [Kubernetes Glossary & Runtime Flow](#2-kubernetes-glossary--runtime-flow)
3. [Local Kubernetes Setup (`kind` + Helm) — Step by Step](#3-local-kubernetes-setup-kind--helm--step-by-step)
4. [What Every Step & Configuration Means](#4-what-every-step--configuration-means)
5. [Inspecting, Updating, Rolling Back & Stopping the App](#5-inspecting-updating-rolling-back--stopping-the-app)
6. [Debugging Guide & Where to Look in Kubernetes](#6-debugging-guide--where-to-look-in-kubernetes)
7. [Managing & Updating Environment Variables (Docker Compose `.env` Parity)](#7-managing--updating-environment-variables-docker-compose-env-parity)
8. [Deploying to GCP Kubernetes (GKE) — Architecture, Steps & Cost Guide](#8-deploying-to-gcp-kubernetes-gke--architecture-steps--cost-guide)
9. [Troubleshooting Runbook](#9-troubleshooting-runbook)
10. [Production Security & Reliability Best Practices](#10-production-security--reliability-best-practices)

---

## 1. Why & When to Use Kubernetes, `kind`, and Helm

| Environment | Best Tool | Why Use It |
| :--- | :--- | :--- |
| **Fast daily coding / single laptop** | **Docker Compose** (`compose.yaml`) | Zero cluster overhead, instant rebuilds, simple `.env` + `./config` bind mount. |
| **Testing K8s deployments locally** | **`kind` + Helm** (`values-local.yaml`) | Runs a real Kubernetes control plane inside Docker on your laptop so you can catch Helm deadlocks, probe bugs, `NetworkPolicy` issues, `readOnlyRootFilesystem` failures, pod kills, and Ingress quirks *before* paying for cloud resources. |
| **Shared team / production** | **Managed K8s (GKE / EKS / AKS) + Helm** (`values-prod.yaml` / `values-gcp.yaml`) | Independent autoscaling of `vernier-harness` on bulk sweeps, zero-downtime rolling upgrades, self-healing pod restarts with checkpoint resume (`XAUTOCLAIM`), hard kernel isolation (`gVisor`) for third-party plugin scripts, secret isolation, TLS, and 1-command rollbacks. |

**Why these three tools together?**
- **Kubernetes** runs and heals your containers across one or many machines, enforces pod firewalls (`NetworkPolicy`), manages secrets/config separately from images, and scales replicas automatically.
- **`kind` (Kubernetes IN Docker)** spins up a lightweight local cluster as a Docker container in ~20 seconds — no VM bloat, easy to delete (`kind delete cluster`) and recreate cleanly.
- **Helm** packages all 20+ Kubernetes YAML manifests (`charts/vernier/templates/`) into a single parameterized, versioned release. You never copy-paste raw YAML between environments; you swap one override file (`values-local.yaml` vs `values-gcp.yaml` vs `values-prod.yaml`).

```mermaid
flowchart TB
    USER["Browser / API Client"] --> ING["Ingress (nginx, SSE buffering off)"]
    ING --> CORE["Deployment: vernier-core (:8000)"]
    CORE -->|"XADD vernier:jobs:harness:*"| REDIS["Redis (Streams + Pub/Sub)"]
    CORE -->|"Metadata + pgvector"| PG["PostgreSQL 17 + pgvector"]
    CORE -->|"Bronze, Silver Parquet, Bundles"| S3["MinIO (local) / GCS or S3 (prod)"]
    REDIS -->|"XREADGROUP / XAUTOCLAIM"| HARN["Deployment: vernier-harness (:8082) + HPA"]
    HARN <--> PG
    HARN -->|"HTTP /internal/v1/* (JWT + ServiceAuth)"| CORE
    HARN -->|"POST /exec (zero secrets, deny-all egress)"| SBX["Deployment: vernier-sandbox (:8090) + HPA"]
    REDIS -->|"vernier:jobs:worker"| WRK["Deployment: vernier-worker"]
    WRK <--> PG
    WRK <--> S3
    MIG["Job: vernier-migrate-install / pre-upgrade hook"] --> PG
```

---

## 2. Kubernetes Glossary & Runtime Flow

### Plain-English Glossary

| Term | Plain-English Meaning | How Vernier Uses It |
| :--- | :--- | :--- |
| **Cluster** | Group of machines (nodes) managed together by K8s. | Local: 1 `kind` node inside Docker. Prod: GKE Autopilot or Standard. |
| **Namespace** | Logical wall isolating resources inside a cluster. | All Vernier resources run in `vernier` (or `vernier-prod`). |
| **Pod** | Smallest running unit (container + shared network/storage). | Each replica of `core`, `harness`, `sandbox`, `worker`, `pg`, `redis`, `minio`. |
| **Deployment** | Controller keeping `N` stateless pods healthy & handling rolling updates. | `vernier-core`, `vernier-worker`, `vernier-harness`, `vernier-sandbox`. |
| **StatefulSet** | Controller for stateful services needing stable DNS + persistent disks. | Optional in-cluster `vernier-pg`, `vernier-redis`, `vernier-minio` (`enabled: true` in `values-local.yaml`, `false` in prod). |
| **Job / Helm Hook** | Runs a pod once to completion (`alembic upgrade head`) and exits. | On **fresh install**: regular Job `vernier-migrate-install` (no deadlock). On **upgrade**: `pre-upgrade` hook `vernier-migrate` (runs before rolling Deployments). |
| **InitContainer** | Helper container that must exit `0` before the main container starts. | `wait-for-pg` (in `job-migrate`), `wait-for-schema` (in `core`, `worker`, `harness` waiting for `meta.schema_version >= 14`). |
| **Service (`ClusterIP`)** | Stable internal DNS name & load balancer inside the cluster. | `vernier-core:8000`, `vernier-harness:8082`, `vernier-sandbox:8090`, `vernier-pg:5432`, `vernier-redis:6379`, `vernier-minio:9000`. |
| **Ingress** | Reverse proxy exposing HTTP/HTTPS traffic from outside the cluster. | Routes `/` → `vernier-core:8000` with SSE buffering disabled. Never exposes `vernier-sandbox` or `vernier-harness`. |
| **ConfigMap** | Non-sensitive files or key-value config mounted into pods. | `vernier-config` (`runtime.yaml`, `llm.yaml`, `agents.yaml`, `access.yaml`) and `vernier-prompts` (`planner.yaml`) mounted read-only at `/config`. |
| **Secret** | Sensitive credentials stored separately from images and ConfigMaps. | Split by blast radius: `vernier-core-secrets` (Core + Worker + Migrate) and `vernier-harness-secrets` (Harness only). **Zero secrets in `vernier-sandbox`.** |
| **PVC / PV** | PersistentVolumeClaim / PersistentVolume: durable disk surviving pod restarts. | Stores Postgres data, Redis AOF log, and MinIO objects in local/in-cluster setups. |
| **Probes** | Periodic health checks telling K8s when to restart (`liveness`) or stop routing traffic (`readiness`). | `core`: `/healthz` + `/readyz`; `harness`: `/healthz` + `/readyz`; `sandbox`: `/healthz` + `/readyz`; `worker`: DB heartbeat age `< 60s`. |
| **HPA / KEDA** | Autoscaler adding/removing pods under load. | CPU-based HPA for `vernier-harness` & `vernier-sandbox`; optional KEDA `ScaledObject` on Redis Stream lag (`harness.keda.enabled`). |
| **PDB** | PodDisruptionBudget guaranteeing minimum pods stay up during maintenance. | `minAvailable: 1` for `vernier-core` and `vernier-harness` in prod. |
| **NetworkPolicy** | Pod-level firewall controlling allowed ingress/egress traffic. | `vernier-sandbox` has **egress: [] (deny-all)** and allows ingress only from `vernier-harness`. |
| **RuntimeClass (`gvisor`)** | Runs containers under a hardened sandbox kernel (`runsc`). | Enabled on `vernier-sandbox` in prod / GKE Sandbox; `""` in local `kind`. |
| **Helm Chart / Release** | Templates (`charts/vernier/`) + values file installed as a named release (`vernier`). | Atomic-like safe upgrades in Helm v4 via `--rollback-on-failure`. |

### What Happens at Runtime Inside K8s

1. **User request → Ingress → `vernier-core`:** Browser hits `http://localhost:8000` (or `https://vernier.yourdomain.com`). Core authenticates the user, checks budgets in Postgres, signs a short-lived `X-Vernier-Principal` JWT (`900s`), persists the run, and appends a `RunJob` to Redis Stream `vernier:jobs:harness:run`.
2. **Redis Stream → `vernier-harness`:** Any idle Harness replica claims the job via `XREADGROUP`, pins active plugin hashes (`bundle_pins`), takes a frozen memory snapshot, and runs the checkpointed 7-pillar loop. If a pod dies mid-run, another Harness pod reclaims the pending entry via `XAUTOCLAIM` and resumes from the last `run_checkpoints` row.
3. **Harness → Core Internal RPC:** Tool calls (`duckdb_sql`, `doc_search`, `web_search`, `web_fetch`, `create_view`, `record_decision`, `commit`) call `http://vernier-core:8000/internal/v1/*` with `X-Vernier-Principal` + `X-Vernier-Service-Auth`. Core enforces `sql_guard`, project scoping, `:memory:` DuckDB over Silver Parquet from MinIO/S3/GCS, and HITL `args_digest` verification.
4. **Harness → `vernier-sandbox`:** Active Tier B plugin scripts/hooks and Claude Code aliases (`Bash`/`Read`/`Write`/`Edit`/`Grep`/`Glob`) execute via `http://vernier-sandbox:8090/exec` with zero secrets, read-only rootfs, and deny-all egress.
5. **Live SSE across replicas:** Harness writes `RunEvent` rows to Postgres (gapless monotonic `seq`) and publishes to Redis Pub/Sub `vernier:events:run:<run_id>`. Any Core replica streams SSE frames to the browser with `Last-Event-ID` replay.
6. **Zero-restart skill hot-reload:** `POST /v1/plugins/install` + `/approve` stores the SHA-256 tarball in S3/MinIO/GCS and broadcasts `vernier:control:plugins:reloaded` on Redis Pub/Sub. Every Harness pod refreshes immediately (`plugin.reloaded`) in `< 2s`.
7. **Bulk batches & Worker:** `POST /v1/batches` fans out `bulk_research` to `vernier:jobs:harness:batch` (consumed by `vernier-harness`) and `bulk_ingest` to `vernier:jobs:worker` (consumed by `vernier-worker` alongside `pipeline_sync`, `dlq_replay`, and `watch_eval`).

---

## 3. Local Kubernetes Setup (`kind` + Helm) — Step by Step

### Prerequisites
- Docker Desktop / OrbStack / Linux Docker Engine (**6+ GB RAM, 4+ CPUs** recommended)
- `kubectl`, `helm` (v4+), `kind` (`v0.33+`)

> If `kubectl` lives at `~/.local/bin/kubectl` and isn't in `PATH`, export `PATH="$HOME/.local/bin:$PATH"`.

### Fast Path — Unified Python CLI (`vernier k8s`, `vernier compose`, `vernier cloud`)

All legacy bash wrapper scripts under `scripts/` have been retired and replaced by one organized Python CLI (`vernier` / `omni-bi`; see [Unified CLI Guide](../guides/cli_guide.md)) with universal **`--dry-run`**, secret redaction, and destructive confirmation guards:

| Task | Command |
| :--- | :--- |
| **Start / build / deploy** (`kind` cluster, `ingress-nginx`, secrets, Helm release) | `uv run vernier k8s up` *(preview first with `--dry-run`)* |
| **Re-deploy after values/chart edits only** | `uv run vernier k8s up --skip-build --no-load` |
| **Check cluster, pods, `/readyz`, queues, or logs** | `uv run vernier k8s status --queues --logs --tail 40` |
| **Pause app safely** (scales Deployments to `0`; keeps DB/Redis/MinIO/PVCs) | `uv run vernier k8s pause` *(add `--include-stateful` to pause StatefulSets too)* |
| **Stop `kind` node container** (frees all CPU/RAM; preserves disk state) | `uv run vernier k8s stop-cluster` |
| **Fast resume** after `pause` or `stop-cluster` | `uv run vernier k8s resume` |
| **Uninstall Helm release** (keeps PVCs, Secrets, Namespace) | `uv run vernier k8s uninstall` |
| **Wipe PVCs (+ optional Secrets/Namespace)** (destructive; asks confirmation unless `--yes`) | `uv run vernier k8s wipe --purge-namespace` |
| **Delete local `kind` cluster** (+ optional local Vernier images) | `uv run vernier k8s delete-cluster --clean-images` |
| **Full end-to-end smoke test** (hot-reload, settings reload, model allowlist, PDF/DOCX, Phase 5) | `uv run vernier k8s smoke` *(or `vernier k8s up --with-smoke`)* |

```bash
# Preview every command before executing (changes nothing):
uv run vernier k8s up --with-smoke --dry-run

# Build, deploy, and run full smoke test:
uv run vernier k8s up --with-smoke

# When local auth or OMNI_API_KEY is enabled, pass credentials for API checks:
SMOKE_ADMIN_EMAIL=admin@example.com SMOKE_ADMIN_PASSWORD='...' uv run vernier k8s smoke
# or: OMNI_API_KEY='...' uv run vernier k8s smoke

# Re-deploy chart/values edits and re-run smoke without rebuilding images:
uv run vernier k8s up --skip-build --no-load --with-smoke
```

### Manual Step-by-Step (What the Script Does)

#### Step 1 — Create the `kind` cluster (`deploy/kind/kind-config.yaml`)
```bash
kind create cluster --name vernier-local --config deploy/kind/kind-config.yaml
kubectl apply -f https://raw.githubusercontent.com/kubernetes/ingress-nginx/main/deploy/static/provider/kind/deploy.yaml
kubectl wait --namespace ingress-nginx --for=condition=ready pod \
  --selector=app.kubernetes.io/component=controller --timeout=180s
```

#### Step 2 — Build images & load them into `kind`
```bash
docker build -f Dockerfile         -t vernier/core:dev .
docker build -f Dockerfile.harness -t vernier/harness:dev .
docker build -f Dockerfile.sandbox -t vernier/sandbox:dev .

kind load docker-image vernier/core:dev vernier/harness:dev vernier/sandbox:dev --name vernier-local
```
> Note: `vernier/core:dev` runs `vernier-core`, `vernier-worker`, and `vernier-migrate`. There is no `Dockerfile.core`.

#### Step 3 — Create namespace & split least-privilege Secrets
```bash
kubectl create namespace vernier --dry-run=client -o yaml | kubectl apply -f -

MASTER_KEY=$(python3 -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())')
INTERNAL_JWT_KEY=$(openssl rand -hex 32)
INTERNAL_SVC_TOKEN=$(openssl rand -hex 32)
DB_URL="postgresql+asyncpg://vernier:changeme@vernier-pg:5432/vernier"
REDIS_URL="redis://vernier-redis:6379/0"

kubectl -n vernier create secret generic vernier-core-secrets \
  --from-literal=OMNI_BI_MASTER_KEY="$MASTER_KEY" \
  --from-literal=INTERNAL_JWT_SECRET="$INTERNAL_JWT_KEY" \
  --from-literal=INTERNAL_SERVICE_TOKEN="$INTERNAL_SVC_TOKEN" \
  --from-literal=OMNI_DATABASE_URL="$DB_URL" \
  --from-literal=REDIS_URL="$REDIS_URL" \
  --from-literal=S3_ACCESS_KEY="minioadmin" \
  --from-literal=S3_SECRET_KEY="minioadmin" \
  --from-literal=LLM_API_KEY="${LLM_API_KEY:-ollama}" \
  --from-literal=OMNI_API_KEY=""

kubectl -n vernier create secret generic vernier-harness-secrets \
  --from-literal=OMNI_DATABASE_URL="$DB_URL" \
  --from-literal=REDIS_URL="$REDIS_URL" \
  --from-literal=INTERNAL_SERVICE_TOKEN="$INTERNAL_SVC_TOKEN" \
  --from-literal=LLM_API_KEY="${LLM_API_KEY:-ollama}"
```

#### Step 4 — Deploy with Helm (`values-local.yaml`)
```bash
helm upgrade --install vernier ./charts/vernier \
  --namespace vernier \
  -f ./charts/vernier/values-local.yaml \
  --wait --timeout 6m
```

#### Step 5 — Verify everything
```bash
helm test vernier --namespace vernier --logs
kubectl -n vernier get pods,svc,ingress,networkpolicy
curl -sf http://127.0.0.1:8000/readyz
# Open http://127.0.0.1:8000 in your browser
```

> **Port `8000` vs SearXNG `8080`:** `deploy/kind/kind-config.yaml` maps host port **`8000`** → Ingress `80` (matching Docker Compose's `http://127.0.0.1:8000` and avoiding any clash with SearXNG's `:8080`). If your existing `kind` cluster was created with the older `8080` mapping, run `uv run vernier k8s delete-cluster` and then `uv run vernier k8s up --with-smoke`.  
> **Ingress quirk with `/healthz`:** `ingress-nginx` intercepts `/healthz` externally and returns an empty `200 OK` from the controller itself. Use `http://127.0.0.1:8000/readyz` externally, or test `http://vernier-core:8000/healthz` from inside the cluster (as `helm test` does).

#### Step 6 — Run live chaos & Playwright E2E tests against `kind`
```bash
# Chaos test deletes 1 Harness pod mid-batch, so scale Harness >= 2 replicas first:
helm upgrade vernier ./charts/vernier -n vernier \
  -f ./charts/vernier/values-local.yaml --set harness.replicas=2 --wait --timeout 5m

K8S_BASE_URL=http://127.0.0.1:8000 uv run pytest -m k8s -vv tests/integration/test_k8s_bulk_chaos.py

# Playwright E2E targeting live Ingress (no local fixture server spawned):
cd web && E2E_BASE_URL=http://127.0.0.1:8000 npx playwright test e2e/projects.spec.ts --project=e2e
```
*(Full `workbench.spec.ts` expects `tests/fixtures/mock_script_northeast.json` mounted into `vernier-harness` with `env.omniMockScript` set.)*

#### Optional Add-ons (Helm-Managed): SearXNG (`:8080`) & Docling Serve (`:5001`)

Both services are first-class optional templates in `charts/vernier/` (`deployment-searxng.yaml` and `deployment-docling.yaml`, disabled in base/prod `values.yaml` and enabled in `values-local.yaml`):

```yaml
# charts/vernier/values-local.yaml (or values-myenv.yaml)
env:
  webSearchProvider: "searxng"
  webSearchAllowPrivateHosts: "true"   # required for in-cluster http://searxng:8080
  doclingTimeoutSeconds: "120"

searxng:
  enabled: true        # auto-wires WEB_SEARCH_URL=http://searxng:8080 + NetworkPolicy + ConfigMap
  # In prod, set existingSecret to avoid storing SEARXNG_SECRET in values:
  # existingSecret: "searxng-secret"

docling:
  enabled: true        # auto-wires DOCLING_URL=http://docling:5001 + NetworkPolicy (2-4 GiB RAM recommended)
```

> **Enable Web Search in the UI:** Setting `searxng.enabled: true` wires `WEB_SEARCH_URL` automatically; also toggle **Allow public web search** in the Vernier Settings menu (`⋮`) so runs call `web_search`.  
> **Docling Serve image size (~9.2 GB) & disk space:** `quay.io/docling-project/docling-serve:latest` is ~9.2 GB on disk, so copying it into `kind`'s `containerd` requires **> 12 GB free** on Docker/`containerd`'s partition (`/`). `uv run vernier k8s up` streams small images (`pg`, `redis`, `minio`, `searxng`) directly via Python pipe (`docker save | ctr images import`, avoiding `/tmp` tmpfs quota failures) and skips Docling unless `--preload-docling` is passed. If your laptop is tight on disk or RAM, leave `docling.enabled: false` — Vernier falls back cleanly to local `pypdf`/DOCX extraction.

Verify both services inside the cluster:
```bash
helm upgrade vernier ./charts/vernier -n vernier \
  -f ./charts/vernier/values-local.yaml --rollback-on-failure --timeout 8m
kubectl -n vernier get pods -l 'app in (searxng,docling)'
kubectl -n vernier exec deploy/vernier-core -- python -c \
  "import urllib.request; print(urllib.request.urlopen('http://searxng:8080/search?q=test&format=json', timeout=5).read()[:160])"
kubectl -n vernier exec deploy/vernier-core -- python -c \
  "import urllib.request; print(urllib.request.urlopen('http://docling:5001/health', timeout=5).read())"
```

---

## 4. What Every Step & Configuration Means

### Command Flag Meanings

| Flag / Command | What It Actually Does |
| :--- | :--- |
| `node-labels: "ingress-ready=true"` | Lets `ingress-nginx` schedule onto the `kind` control-plane node and bind host ports `8000`/`8443` → container `80`/`443` (matching Compose `:8000` and avoiding SearXNG `:8080`). |
| `kind load docker-image ...` | Copies local Docker images directly into `kind`'s internal containerd store (since `kind` cannot see your host Docker daemon by default). |
| `imagePullPolicy: IfNotPresent` | Uses the locally loaded image instead of trying to pull `vernier/core:dev` from Docker Hub (`ImagePullBackOff`). |
| `helm upgrade --install` | Creates the release on first run, upgrades it idempotently on subsequent runs. |
| `--wait` *(Helm v4)* | Defaults to the `watcher` strategy — waits until Deployments, StatefulSets, and Jobs are healthy before returning `0`. (Without `--wait`, Helm v4 defaults to `hookOnly`.) |
| `--rollback-on-failure` *(Helm v4)* | Replaces Helm v3's `--atomic`. Automatically enables `--wait=watcher` and rolls back to the last good revision if an upgrade fails. |
| `helm test vernier --logs` | Runs the `tests/test-smoke.yaml` hook pod inside the cluster and prints its stdout (`/healthz`, `/readyz`, `/internal/v1/tools` `401` check). |
| `kubectl exec -i ... -- python -` | **`-i` (stdin)** is mandatory when piping an inline script via heredoc (`<<'PY'`). Without `-i`, Python reads empty EOF and exits silently. |

### Why `job-migrate.yaml` Uses Different Behavior on Install vs. Upgrade

A classic Helm trap is marking the Alembic migration Job as `helm.sh/hook: post-install,pre-upgrade`:
- On a **fresh install** with in-chart PostgreSQL, `helm --wait` waits for `vernier-core`/`worker`/`harness` to become Ready *before* running `post-install` hooks — while those pods' `wait-for-schema` initContainers wait for `job-migrate` to finish. **Circular deadlock!**

Vernier avoids this cleanly in `charts/vernier/templates/job-migrate.yaml`:
- **Fresh install (`.Release.IsInstall == true`):** Deploys as a normal `batch/v1` `Job` named `vernier-migrate-install` *alongside* `vernier-pg`. `wait-for-pg` waits for Postgres, runs `alembic upgrade head`, writes `meta.schema_version = 14`, and `core`/`worker`/`harness` start cleanly (`~40s` total!).
- **Every upgrade (`.Release.IsUpgrade == true`):** Deploys as a `helm.sh/hook: pre-upgrade` Job named `vernier-migrate` so migrations finish **before** any new Deployment pods roll out.

### Key `charts/vernier/values*.yaml` Settings Explained

| Key Path | What It Controls | Local (`values-local.yaml`) | Prod (`values-prod.yaml`) |
| :--- | :--- | :--- | :--- |
| `images.<svc>.{repository,tag,digest}` | Image ref. If `digest` (`sha256:...`) is set, it overrides `tag` for immutable rollbacks. | `tag: dev`, `IfNotPresent` | Pin `@sha256:...` digest |
| `env.storeBackend` / `blobBackend` / `busBackend` | Selects Postgres / S3 / Redis backends (`sqlite`/`local`/`memory` are offline-test only). | `postgres` / `s3` / `redis` | `postgres` / `s3` / `redis` |
| `env.harnessMode` | `remote` dispatches runs to `vernier-harness` over Redis Streams; `inprocess` runs inside Core. | `remote` | `remote` |
| `env.llmProvider` / `llmBaseUrl` / `llmModel` | LLM backend (`mock`, `openai`, `openrouter`). | `mock` (zero key needed) | `openrouter` or `openai` |
| `env.s3UsePathStyle` / `s3AutoCreateBucket` | Path-style URLs (`http://minio:9000/vernier`) and bucket auto-create on startup. | `"true"` / `"true"` | `"false"` / `"false"` (AWS S3); see §8 for GCS |
| `env.expectedSchemaVersion` | Target `meta.schema_version` waited on by `wait-for-schema` initContainer. Must match migration head (`14`). | `"14"` | `"14"` |
| `env.deploymentMode` | `self_hosted` or `hosted` (`DEPLOYMENT_MODE` on Core; echoed into Layer 1 system prompt). | `"self_hosted"` | `"hosted"` or `"self_hosted"` |
| `env.llmGatewayMode` | `core` routes all Harness LLM calls through Core `POST /internal/v1/llm/chat` so API keys never enter Harness (`direct` is test-only). | `"core"` | `"core"` |
| `config.runtime.sql.memory_limit` | DuckDB memory cap **per query**. Keep `<= 50%` of `core.resources.limits.memory` to prevent `OOMKilled` (137). | `"512MB"` (Core limit `1536Mi`) | `"1GB"` (Core limit `2Gi`) |
| `Settings -> Limits & Budgets` (`runtime_settings`) | Live DB-backed `max_steps`, `max_tool_calls`, `max_tokens_per_run`, `wall_clock_seconds`, `llm_timeout_seconds`, `sandbox_timeout_seconds`, `allow_user_model_override`, and monthly org/user token & USD caps (hot-reloaded via Redis Pub/Sub). | Managed in Admin UI | Managed in Admin UI |
| `core/worker/harness/sandbox.resources` | `requests` = guaranteed (and what GKE Autopilot bills on!); `limits` = hard cgroup ceiling (`OOMKilled` if exceeded). | Small (fits 1 laptop node) | HA sized |
| `harness.terminationGracePeriodSeconds` | Time K8s waits after `SIGTERM` for Harness to flush its step checkpoint and exit cleanly. | `45` | `45` |
| `sandbox.runtimeClassName` | Selects kernel sandbox runtime (`gvisor` = `runsc`). | `""` (not installed in stock `kind`) | `"gvisor"` |
| `postgresql` / `redis` / `minio.enabled` | Toggles in-cluster `StatefulSet`s vs external managed services (Cloud SQL / Memorystore / GCS / RDS / S3). | `true` | `false` |
| `searxng.enabled` / `docling.enabled` | Deploys Helm-managed SearXNG (`:8080`) and Docling Serve (`:5001`) with `NetworkPolicy` and auto-wires `WEB_SEARCH_URL` / `DOCLING_URL`. | `true` (disable Docling if RAM < 8 GB) | `false` (enable as needed) |
| `networkPolicy.ollamaEgressCidr` | Single host CIDR allowed on `ollamaEgressPort` (`11434`) from Core & Worker for local host Ollama embeddings in `kind`. | `"172.27.0.1/32"` | `""` |
| `secrets.llmApiKey` | Optional override: when non-empty, creates `vernier-llm-secret` and auto-rolls Core, Worker, and Harness. | Fill in gitignored `values-local.yaml` | `""` (use Secret Manager / ESO) |
| `ingress.annotations` | `proxy-buffering: "off"` and `proxy-read-timeout: "3600"` keep live SSE streams flowing without buffering or 60s disconnects; `proxy-body-size: "200m"` matches `upload_max_mb`. | Enabled (`host: ""` matches `localhost`) | TLS + cert-manager + `blockInternalSnippet: true` |
| `networkPolicy.enabled` | Enforces pod-level firewall (`vernier-sandbox` egress = `[]`, metadata IP `169.254.169.254/32` blocked). | `true` | `true` |
| `podSecurityContext` / `containerSecurityContext` | PSS `restricted`: non-root UID `1000`, `readOnlyRootFilesystem: true`, `allowPrivilegeEscalation: false`, `capabilities.drop: ["ALL"]`, `seccompProfile: RuntimeDefault`. | Always on | Always on |

---

## 5. Inspecting, Updating, Rolling Back & Stopping the App

### Everyday Inspection

```bash
# Quick overview of everything in namespace `vernier`
kubectl -n vernier get pods,svc,sts,pvc,jobs,ingress,networkpolicy,hpa,pdb

# Helm release status & history (Helm v4: omit legacy -a/--all)
helm list -n vernier
helm status vernier -n vernier
helm history vernier -n vernier
helm get values vernier -n vernier

# Live CPU/RAM usage (requires metrics-server in cluster)
kubectl -n vernier top pods

# Direct port-forward (bypasses Ingress; handy for MinIO Console or debugging /healthz)
kubectl -n vernier port-forward svc/vernier-core 8000:8000
kubectl -n vernier port-forward svc/vernier-harness 8082:8082
kubectl -n vernier port-forward svc/vernier-minio 9001:9001   # http://127.0.0.1:9001
```

### Upgrading & Rolling Back

```bash
# 1. Preview changes (optional: if helm-diff plugin is installed)
helm diff upgrade vernier ./charts/vernier -n vernier -f ./charts/vernier/values-prod.yaml

# 2. Safe upgrade with automatic rollback on failure (Helm v4 flag)
helm upgrade vernier ./charts/vernier \
  --namespace vernier \
  -f ./charts/vernier/values-prod.yaml \
  --rollback-on-failure --timeout 8m

# 3. Manual rollback to a prior revision
helm history vernier -n vernier
helm rollback vernier <REVISION> -n vernier --wait
```

### Stopping, Removing Data & Cleaning Your System (Local & Deployed)

Use `--dry-run` on any `vernier` command below to preview the exact actions before running them.

#### 0. Before Wiping Anything — Back Up Your Data

- **Docker Compose:** `uv run vernier compose backup --out ./backups` *(runs `omni-bi backup` inside `vernier-api`, copies `/data/backups` to host, and dumps PostgreSQL to `./backups/postgres.sql`)*
- **Local `kind` or Production K8s:**
  ```bash
  kubectl -n vernier exec deploy/vernier-core -- omni-bi backup --out /tmp/backups
  kubectl -n vernier cp vernier/$(kubectl -n vernier get pod -l app=vernier-core -o jsonpath='{.items[0].metadata.name}'):/tmp/backups ./backups
  # Managed DB: take a Cloud SQL / RDS snapshot and sync your S3/GCS bucket before teardown!
  ```

#### A. Local Docker Compose Cleanup Ladder

| Goal | Command (`vernier` CLI) | Raw Equivalent | Data Kept? |
| :--- | :--- | :--- | :---: |
| **Pause containers** (free CPU; restart instantly) | `uv run vernier compose stop` | `docker compose stop` | **Yes** |
| **Stop & remove containers/networks** | `uv run vernier compose down` | `docker compose down --remove-orphans` | **Yes** (volumes intact) |
| **Wipe ALL Compose data volumes** (+ optional `./data/`) | `uv run vernier compose down --wipe-data --include-local-dir` | `docker compose --profile search --profile docs --profile actions down -v --remove-orphans && rm -rf ./data` | **No — irreversible** |
| **Reclaim Docker images & build cache** | `uv run vernier compose clean --drop-docling --prune-builder` | `docker image rm vernier/{core,harness,sandbox}:dev quay.io/docling-project/docling-serve:latest && docker builder prune -f` | Removes images/cache only |

Named Compose volumes erased by `--wipe-data`: `pg_data`, `redis_data`, `minio_data`, `vernier_data`, `n8n_data`.  
Verify clean state: `uv run vernier compose status` (confirms port `8000` is free and zero matching volumes remain).

#### B. Local `kind` + Helm Cleanup Ladder

| Goal | Command (`vernier` CLI) | Raw Equivalent | Data Kept? |
| :--- | :--- | :--- | :---: |
| **Pause app only** | `uv run vernier k8s pause` | `kubectl -n vernier scale deploy vernier-core vernier-worker vernier-harness vernier-sandbox --replicas=0` | **Yes** |
| **Pause app + Postgres/Redis/MinIO** | `uv run vernier k8s pause --include-stateful` | Add `kubectl -n vernier scale sts vernier-pg vernier-redis vernier-minio --replicas=0` | **Yes** (PVCs intact) |
| **Stop entire `kind` node container** | `uv run vernier k8s stop-cluster` | `docker stop vernier-local-control-plane` | **Yes** (resume: `vernier k8s resume`) |
| **Restart one service** | `kubectl -n vernier rollout restart deploy/vernier-harness` | Same | **Yes** |
| **Uninstall Helm release only** | `uv run vernier k8s uninstall` | `helm uninstall vernier -n vernier` | **Yes** (PVCs, Secrets, Namespace stay!) |
| **Wipe all data in namespace (keep cluster)** | `uv run vernier k8s wipe` | `helm uninstall vernier -n vernier && kubectl -n vernier delete pvc --all` | **No — destroys DB/Redis/MinIO PVCs** |
| **Purge data + Secrets + ConfigMaps + Namespace** | `uv run vernier k8s wipe --purge-namespace` | Above + `kubectl delete namespace vernier` | **No — removes everything in namespace** |
| **Delete entire local `kind` cluster + Vernier images** | `uv run vernier k8s delete-cluster --clean-images` | `kind delete cluster --name vernier-local && docker image rm vernier/{core,harness,sandbox}:dev` | **No — completely clean laptop** |

> **What `docker system prune --volumes` does:** Only run it manually if you accept wiping **unrelated** stopped Docker containers/volumes across your whole machine. Prefer `vernier k8s delete-cluster --clean-images` and `vernier compose clean`.  
> **Post-cleanup check:** `kind get clusters`, `kubectl config get-contexts`, `docker ps -a`, `docker volume ls | grep vernier`, and `ss -ltnp | grep 8000` (or `lsof -i :8000`).

#### C. Deployed / Production Kubernetes Cleanup Ladder (GKE, EKS, AKS)

> **Critical:** `helm uninstall vernier -n vernier` **does NOT delete** PVCs/PVs, Secrets, `ExternalSecret`s, `cert-manager` TLS secrets/`ClusterIssuer`, `ingress-nginx` LoadBalancer & static IPs, DNS `A` records, Cloud SQL/RDS, Memorystore/ElastiCache, versioned GCS/S3 buckets, Artifact Registry/ECR, Secret Manager entries, or IAM/Workload Identity bindings!

1. **Temporary cost pause (keeps ALL data, reduces compute spend):**
   ```bash
   # Preview first, then pause (lowers HPA minReplicas so autoscaler won't bounce pods back up):
   uv run vernier cloud pause --provider gcp --db-instance vernier-pg --dry-run
   uv run vernier cloud pause --provider gcp --db-instance vernier-pg
   # Resume later:
   uv run vernier cloud resume --provider gcp --db-instance vernier-pg --replicas 2
   ```
2. **Application-only uninstall (keeps managed DB/Redis/buckets/secrets):**
   ```bash
   uv run vernier cloud uninstall --namespace vernier --release vernier --addons --dry-run
   ```
3. **Full data wipe & zero-billing teardown on GCP (ordered automatically + runs orphan audit):**
   ```bash
   uv run vernier cloud destroy \
     --provider gcp \
     --project "${PROJECT_ID}" \
     --region "${REGION}" \
     --cluster "${CLUSTER}" \
     --db-instance vernier-pg \
     --redis-instance vernier-redis \
     --bucket "${PROJECT_ID}-vernier-data" \
     --repo vernier \
     --disable-deletion-protection \
     --delete-secrets \
     --dry-run
   # Remove --dry-run when ready (prompts for confirmation; pass --yes only in CI).
   ```
   Under the hood, `destroy` executes in strict dependency order: Helm releases (`vernier`, `ingress-nginx`, `cert-manager` to release LoadBalancers) → PVCs & namespace → GKE cluster → clear deletion protection & delete Cloud SQL → Memorystore Redis → empty **all versions** in the versioned GCS bucket (`--all-versions`) & delete bucket → Artifact Registry → optional Secret Manager secrets → runs **`vernier cloud audit`** to list any surviving Persistent Disks, Static IPs, Forwarding Rules, or snapshots.
   *(Also remove your DNS `A` record and any dedicated IAM service account + HMAC keys if no longer needed.)*

4. **AWS EKS & Azure AKS Quick Teardown Mapping** (run `uv run vernier cloud destroy --provider eks|aks ... --dry-run` for blueprint commands):

| Component | GCP GKE | AWS EKS | Azure AKS |
| :--- | :--- | :--- | :--- |
| **App & Ingress** | `helm uninstall vernier/ingress-nginx/cert-manager` | Same (verify ALB/NLB deleted) | Same (verify Public IP released) |
| **Cluster** | `gcloud container clusters delete` | `eksctl delete cluster` | `az aks delete` |
| **PostgreSQL 17** | `gcloud sql instances delete` | `aws rds delete-db-instance` | `az postgres flexible-server delete` |
| **Redis** | `gcloud redis instances delete` | `aws elasticache delete-replication-group` | `az redis delete` |
| **Object Storage** | `gcloud storage rm --recursive --all-versions` + delete | Empty S3 versions/delete-markers + `aws s3 rb` | Delete container/storage account |
| **Registry / Secrets** | Artifact Registry + Secret Manager | `aws ecr delete-repository` + Secrets Manager | `az acr delete` + Key Vault |

---

## 6. Debugging Guide & Where to Look in Kubernetes

### The 5-Step Debugging Workflow

Whenever a pod is unhealthy or a request misbehaves, run these in order:

```bash
# 1. Find the unhappy pod (note READY, STATUS, RESTARTS)
kubectl -n vernier get pods

# 2. Read K8s events (scheduling, image pull, probe failures, OOMKilled, PVC binding)
kubectl -n vernier describe pod <pod-name>

# 3. Read container logs (add -c wait-for-schema for Init:0/1, or --previous after a crash!)
kubectl -n vernier logs <pod-name> --tail=100
kubectl -n vernier logs <pod-name> -c wait-for-schema
kubectl -n vernier logs <pod-name> --previous

# 4. Run commands inside the running pod (use -i for piped stdin)
kubectl -n vernier exec -it deploy/vernier-core -- omni-bi doctor

# 5. Check recent cluster-wide events in the namespace
kubectl -n vernier get events --sort-by=.lastTimestamp | tail -n 30
```

### Where to Look for Each Symptom

| What's Broken | Pod / Service | What to Check |
| :--- | :--- | :--- |
| UI loads blank or 502/504 | `ingress-nginx` + `vernier-core` | `kubectl -n ingress-nginx logs deploy/ingress-nginx-controller --tail=50`; `kubectl -n vernier logs deploy/vernier-core`. |
| Pods stuck at `Init:0/1` | `job/vernier-migrate-install` or `vernier-migrate` | `kubectl -n vernier get jobs`; `kubectl -n vernier logs job/vernier-migrate-install`; verify `vernier-pg-0` is `1/1 Running`. |
| Run stays `queued` or stalls | `vernier-redis` + `vernier-harness` | Check `vernier-harness` logs for errors, inspect `XPENDING` on `vernier:jobs:harness:run` (snippet below). |
| Run fails with `401`/`403`/`503` on tool call | `vernier-core` + `vernier-harness` | Check `INTERNAL_JWT_SECRET` (Core only), `INTERNAL_SERVICE_TOKEN` (must match in Core **and** Harness secrets!), and `NetworkPolicy`. |
| Plugin installed, never picked up | `vernier-core` + `vernier-harness` | Confirm `status == "active"` via `/v1/plugins/installed`; grep Harness logs for `plugin.reloaded`. |
| Sandbox script or `Bash` alias fails | `vernier-sandbox` + `vernier-harness` | `kubectl -n vernier logs -l app=vernier-sandbox --tail=100`. Verify plugin is `tier_b_sandbox` + `active`, and script writes only to `/workspace` or `/tmp`. |
| Bulk `bulk_ingest` batch stuck | `vernier-worker` + `vernier-redis` | `kubectl -n vernier logs -l app=vernier-worker --tail=100`; check `vernier:jobs:worker` lag and `vernier:jobs:dlq`. |
| Bulk `bulk_research` batch has `dlq` items | `vernier-harness` + `vernier-redis` | Inspect `GET /v1/batches/{batch_id}` item `.error` field and `vernier:jobs:dlq`. |
| Learned `SKILL.md` draft missing | `vernier-harness` (`reflector-workers`) | Grep Harness logs for `reflector.drafted`; inspect `vernier:learning:completed`. Remember Reflector only creates `draft` entries — never auto-activates. |
| Core `/readyz` returns `503` | `vernier-core` / `vernier-worker` / `vernier-pg` / `vernier-redis` | `kubectl -n vernier exec deploy/vernier-core -- python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8000/readyz').read().decode())"` (read `db`, `worker`, `worker_age_seconds`, `redis`, `llm` fields). |
| PDF/DOCX report export fails or times out (`504`) | `vernier-core` | PDF/DOCX exports run offline in-process via **WeasyPrint + CairoSVG + `python-docx`** (no Chromium, no `/dev/shm`, zero outbound egress; Fontconfig caches write to `XDG_CACHE_HOME=/tmp/.cache`). Verify `EXPORT_TIMEOUT_SECONDS`, `EXPORT_MAX_CONCURRENCY`, `EXPORT_MAX_CHART_ROWS`, and check pod memory/logs. |

### Copy-Pasteable Diagnostic One-Liners

```bash
# 1. Inspect Redis Streams queue depths, consumer groups, and DLQ
kubectl -n vernier exec -it vernier-redis-0 -- redis-cli --no-auth-warning <<'EOF'
XLEN vernier:jobs:harness:run
XLEN vernier:jobs:harness:batch
XLEN vernier:jobs:worker
XLEN vernier:learning:completed
XLEN vernier:jobs:dlq
XINFO GROUPS vernier:jobs:harness:run
XPENDING vernier:jobs:harness:run harness-workers
XRANGE vernier:jobs:dlq - + COUNT 5
EOF

# 2. Inspect Postgres schema version, active runs, batches, and plugins
kubectl -n vernier exec -it vernier-pg-0 -- psql -U vernier -d vernier -c \
  "SELECT key, value FROM meta WHERE key IN ('schema_version','worker_heartbeat');
   SELECT status, COUNT(*) FROM runs GROUP BY status;
   SELECT batch_id, job_type, status, completed_items, failed_items FROM batch_jobs ORDER BY created_at DESC LIMIT 5;
   SELECT plugin_id, trust_tier, status, LEFT(active_sha256, 8) AS sha FROM plugins ORDER BY updated_at DESC LIMIT 10;"

# 3. Check live hot-reload logs across every Harness replica
kubectl -n vernier logs -l app=vernier-harness --tail=50 | grep "plugin.reloaded"

# 4. Run Vernier's built-in 8-check diagnostic inside Core
kubectl -n vernier exec -it deploy/vernier-core -- omni-bi doctor

# 5. Verify Sandbox holds zero secrets and blocks outbound metadata egress
kubectl -n vernier exec -i deploy/vernier-sandbox -- python - <<'PY'
import os, socket, sys
for k in ("OMNI_BI_MASTER_KEY", "INTERNAL_JWT_SECRET", "INTERNAL_SERVICE_TOKEN", "OMNI_DATABASE_URL", "REDIS_URL", "S3_ACCESS_KEY", "S3_SECRET_KEY", "LLM_API_KEY"):
    if os.environ.get(k):
        sys.exit(f"FAIL leaked {k}")
print("PASS zero secrets in sandbox")
try:
    s = socket.create_connection(("169.254.169.254", 80), timeout=2)
    s.close()
    print("WARN egress NOT blocked (check CNI NetworkPolicy support)")
except OSError as exc:
    print(f"PASS egress blocked ({exc})")
PY
```

---

## 7. Managing & Updating Environment Variables (Docker Compose `.env` Parity)

In Docker Compose, everything lived in one `.env` file plus `./config/*.yaml`. In Kubernetes, **non-sensitive config** and **secrets** are separated so you never leak credentials into `helm get values`, git, or `vernier-sandbox`:

| Docker Compose | Kubernetes Equivalent | Auto-Restarts Pods? |
| :--- | :--- | :--- |
| Non-secret knobs in `.env` (`LLM_MODEL`, `HARNESS_MODE`, `PLUGIN_GITHUB_ALLOWLIST`) | `env.*` inside your override `values-myenv.yaml` | **Yes** (Helm updates Deployment env → rolling restart) |
| `./config/*.yaml` & `prompts/planner.yaml` | `config.*` inside `values-myenv.yaml` → `ConfigMap` | **Yes** (`checksum/config` annotation auto-triggers rolling restart!) |
| Secret keys in `.env` (`OMNI_BI_MASTER_KEY`, `LLM_API_KEY`, DB/Redis/S3 creds) | Split K8s Secrets: `vernier-core-secrets` and `vernier-harness-secrets` (or GCP Secret Manager + ESO in prod) | **No** — run `kubectl rollout restart deploy/...` after editing a Secret |
| `vernier-sandbox` | Receives **zero** secrets — only non-secret slot/memory settings | N/A |

### Workflow A — Non-Secret Vars & `config/*.yaml` (Recommended: `values-myenv.yaml`)

Keep a **gitignored** override file (just like `.env`), e.g. `values-myenv.yaml`:

```yaml
env:
  deploymentMode: "self_hosted"
  llmGatewayMode: "core"
  llmProvider: openrouter
  llmModel: openrouter/free
  pluginAllowAutoActivateTierA: "false"
  pluginGithubAllowlist: "github.com"

config:
  runtime:
    sql:
      memory_limit: "512MB"
```
*(Operational limits — `max_steps`, `max_tool_calls`, `max_tokens_per_run`, timeouts, `allow_user_model_override`, and monthly quotas — are configured exclusively in **Settings → Limits & Budgets** (`runtime_settings`), never in `values-*.yaml` or `config/agents.yaml`. Likewise, enter your OpenRouter API key in **Settings → Models & Providers**; `openrouter` / `openrouter/free` and `ollama-local` / `nomic-embed-text` are seeded automatically at startup.)*

Apply with one command — Pods roll out automatically:
```bash
helm upgrade vernier ./charts/vernier \
  --namespace vernier \
  -f ./charts/vernier/values-local.yaml \
  -f ./values-myenv.yaml \
  --rollback-on-failure --timeout 6m
```

### Workflow B — Secrets via `.env.core` & `.env.harness` (Closest to Compose `.env`)

Keep two **gitignored, `chmod 600`** files (never commit them!):

```dotenv
# .env.core (ONLY Core, Worker, and Migrate receive this)
OMNI_BI_MASTER_KEY=<fernet-key>
INTERNAL_JWT_SECRET=<hex-32-bytes>
INTERNAL_SERVICE_TOKEN=<same-hex-32-bytes-as-harness>
OMNI_DATABASE_URL=postgresql+asyncpg://vernier:changeme@vernier-pg:5432/vernier
REDIS_URL=redis://vernier-redis:6379/0
S3_ACCESS_KEY=minioadmin
S3_SECRET_KEY=minioadmin
LLM_API_KEY=<your-api-key>
OMNI_API_KEY=
```

```dotenv
# .env.harness (ONLY Harness receives this — NO master key, NO JWT signing secret, NO S3 creds!)
OMNI_DATABASE_URL=postgresql+asyncpg://vernier:changeme@vernier-pg:5432/vernier
REDIS_URL=redis://vernier-redis:6379/0
INTERNAL_SERVICE_TOKEN=<same-hex-32-bytes-as-core>
LLM_API_KEY=<your-api-key>
```

Idempotently create **or update** them cleanly (never prints secrets to shell history), then restart affected Deployments:

```bash
kubectl -n vernier create secret generic vernier-core-secrets \
  --from-env-file=.env.core --dry-run=client -o yaml | kubectl apply -f -

kubectl -n vernier create secret generic vernier-harness-secrets \
  --from-env-file=.env.harness --dry-run=client -o yaml | kubectl apply -f -

kubectl -n vernier rollout restart deploy/vernier-core deploy/vernier-worker deploy/vernier-harness
kubectl -n vernier rollout status deploy/vernier-core deploy/vernier-worker deploy/vernier-harness
```

### Workflow C — One-Off Local Override (Quick Test Only)

```bash
helm upgrade vernier ./charts/vernier -n vernier --reuse-values \
  --set env.llmModel="openai/gpt-4.1-mini" --wait
```
*(Avoid `--reuse-values` in production because it drifts from git; always pass explicit `-f` files there.)*

### Quick Matrix: Which Service Gets Each Key?

| Variable | Storage | Core | Worker | Harness | Sandbox |
| :--- | :--- | :---: | :---: | :---: | :---: |
| `OMNI_BI_MASTER_KEY` | `vernier-core-secrets` | Yes | Yes | **No** | **No** |
| `INTERNAL_JWT_SECRET` | `vernier-core-secrets` | Yes | No | **No** | **No** |
| `S3_ACCESS_KEY` / `S3_SECRET_KEY` | `vernier-core-secrets` | Yes | Yes | **No** | **No** |
| `INTERNAL_SERVICE_TOKEN` | Both Secrets (must match) | Yes | No | Yes | **No** |
| `OMNI_DATABASE_URL` | Both Secrets | Yes | Yes | Yes | **No** |
| `REDIS_URL` | Both Secrets | Yes | Yes | Yes | **No** |
| `LLM_API_KEY` | Both Secrets (optional) | Optional | Optional | Optional *(not needed when `LLM_GATEWAY_MODE=core`)* | **No** |
| `ALLOW_PRIVATE_LLM_HOSTS` | `values*.yaml` (`env.*`) | Yes | No | **No** | **No** |
| `DEPLOYMENT_MODE` | `values*.yaml` (`env.deploymentMode`) | Yes | No | **No** *(received via `/internal/v1/projects/{id}/intel`)* | **No** |
| `LLM_GATEWAY_MODE` | `values*.yaml` (`env.llmGatewayMode`) | No | No | Yes *(default `core`)* | **No** |
| `OMNI_API_KEY` | `vernier-core-secrets` | Optional | No | **No** | **No** |
| `LLM_PROVIDER`, `LLM_BASE_URL`, `LLM_MODEL` | `values*.yaml` (`env.*`) | Yes | Yes | Yes | **No** |
| `config/*.yaml` | `ConfigMap` (`config.*`) | Yes | Yes | Yes | **No** |
| `SANDBOX_MAX_SLOTS`, `SANDBOX_MAX_MEMORY_MB` | `values*.yaml` (`sandbox.*`) | No | No | No | Yes |

*(Adding any extra non-secret env var to a service without editing templates: put it under `core.extraEnv`, `worker.extraEnv`, or `harness.extraEnv` in your `values-*.yaml`.)*

---

## 8. Deploying to GCP Kubernetes (GKE) — Architecture, Steps & Cost Guide

### Recommended GCP Architecture

- **Compute:** **GKE Autopilot** (regional or single-region) — Google manages and patches nodes, enforces Pod Security Standards, natively supports **GKE Sandbox (`runtimeClassName: gvisor`)**, and bills *only* for requested Pod CPU/RAM (zero idle VM waste). Use **GKE Standard** only if you need bespoke node pools or non-Autopilot tweaks.
- **Images:** **Artifact Registry** (same region as GKE to avoid cross-region egress charges!).
- **Database:** **Cloud SQL for PostgreSQL 17** (`pgvector` supported natively — migration `0010` creates the `vector` extension; current head is `0012` / `meta.schema_version = 14`).
- **Redis:** **Memorystore for Redis** (or an in-cluster Redis `StatefulSet` for low-cost staging).
- **Object Storage:** **Cloud Storage (GCS)** accessed through its S3-compatible XML API using HMAC keys (`S3_ENDPOINT_URL=https://storage.googleapis.com`, `S3_USE_PATH_STYLE=true`, `S3_AUTO_CREATE_BUCKET=false`).
- **Secrets:** **GCP Secret Manager** synced into `vernier-core-secrets` and `vernier-harness-secrets` via **External Secrets Operator (ESO)** (with Workload Identity).
- **TLS & Ingress:** `ingress-nginx` + **cert-manager** (Let's Encrypt) + Cloud DNS, **or** GKE native Ingress/Gateway with a `BackendConfig` setting `timeoutSec: 3600` for SSE streams.

### Monthly GCP Cost Tiers (Rough Estimates, USD/month)

> *Estimates vary by GCP region (e.g. `us-central1` is cheapest), Committed Use Discounts (CUDs), storage volume, and network egress. **LLM API tokens are separate** and often dominate total spend.*

| Tier | Setup | Approx. Infra Cost | Best For |
| :--- | :--- | :--- | :--- |
| **Tier 0: Local `kind`** | Your laptop + Docker | **$0** (+ LLM tokens) | Development, testing manifests, chaos/E2E verification |
| **Tier 1: Lean Staging / Solo** | Zonal GKE Standard (`e2-standard-2` Spot or on-demand), **in-cluster** PG + Redis StatefulSets (`pd-balanced` PVCs), GCS bucket, scaled to 0 overnight | **~$40–$95 / mo** | Demos, personal cloud instance, staging |
| **Tier 2: Small-Team Prod** | GKE Autopilot (2× Core, 2× Harness, 1× Worker, 1–2× Sandbox gVisor), Cloud SQL `db-g1-small` or `db-custom-1-3840` (zonal), Memorystore Basic `1 GB`, GCS | **~$180–$380 / mo** | 5–30 internal users, real workloads |
| **Tier 3: HA Production** | Regional GKE Autopilot + HPA, Cloud SQL Regional HA + PITR, Memorystore Standard HA, GCS versioned, Cloud Armor WAF + Monitoring | **~$500–$1,100+ / mo** | Business-critical multi-team SLA |

### Step-by-Step GCP Deployment

#### Step 1 — Set variables & enable APIs
```bash
export PROJECT_ID="my-vernier-prod"
export REGION="us-central1"
export CLUSTER="vernier-gke"
export REPO="vernier"
export REGISTRY="${REGION}-docker.pkg.dev/${PROJECT_ID}/${REPO}"

gcloud config set project "${PROJECT_ID}"
gcloud services enable \
  container.googleapis.com \
  artifactregistry.googleapis.com \
  sqladmin.googleapis.com \
  redis.googleapis.com \
  secretmanager.googleapis.com \
  servicenetworking.googleapis.com
```

#### Step 2 — Create Artifact Registry & push images (pin digests!)
```bash
gcloud artifacts repositories create "${REPO}" \
  --repository-format=docker --location="${REGION}" \
  --description="Vernier v2.0 container images"

gcloud auth configure-docker "${REGION}-docker.pkg.dev"

# Build & push (prefer Cloud Build in CI if your laptop is slow or ARM64):
TAG="v2.0.0"
docker build -f Dockerfile         -t "${REGISTRY}/core:${TAG}" .
docker build -f Dockerfile.harness -t "${REGISTRY}/harness:${TAG}" .
docker build -f Dockerfile.sandbox -t "${REGISTRY}/sandbox:${TAG}" .
docker push "${REGISTRY}/core:${TAG}"
docker push "${REGISTRY}/harness:${TAG}"
docker push "${REGISTRY}/sandbox:${TAG}"

# Capture immutable digests for values-gcp.yaml:
CORE_DIGEST=$(gcloud artifacts docker images describe "${REGISTRY}/core:${TAG}" --format='value(image_summary.digest)')
HARN_DIGEST=$(gcloud artifacts docker images describe "${REGISTRY}/harness:${TAG}" --format='value(image_summary.digest)')
SBX_DIGEST=$(gcloud artifacts docker images describe "${REGISTRY}/sandbox:${TAG}" --format='value(image_summary.digest)')
echo "core=${CORE_DIGEST} harness=${HARN_DIGEST} sandbox=${SBX_DIGEST}"
```

#### Step 3 — Create GKE Autopilot cluster & install `ingress-nginx` + `cert-manager`
```bash
gcloud container clusters create-auto "${CLUSTER}" \
  --region="${REGION}" \
  --release-channel=regular

gcloud container clusters get-credentials "${CLUSTER}" --region="${REGION}"

helm repo add ingress-nginx https://kubernetes.github.io/ingress-nginx
helm repo add jetstack https://charts.jetstack.io
helm repo update

helm upgrade --install ingress-nginx ingress-nginx/ingress-nginx \
  --namespace ingress-nginx --create-namespace --wait

helm upgrade --install cert-manager jetstack/cert-manager \
  --namespace cert-manager --create-namespace \
  --set crds.enabled=true --wait
```
*(Create a `ClusterIssuer` named `letsencrypt-prod` and point your DNS `A` record for `vernier.yourdomain.com` to the `EXTERNAL-IP` from `kubectl -n ingress-nginx get svc ingress-nginx-controller`.)*

#### Step 4 — Provision Cloud SQL (PG 17), Memorystore (Redis), & GCS Bucket
```bash
# 1. GCS bucket (same region!) + S3-compatible HMAC key (store keys in Secret Manager!)
gcloud storage buckets create "gs://${PROJECT_ID}-vernier-data" \
  --location="${REGION}" --uniform-bucket-level-access
gcloud storage buckets update "gs://${PROJECT_ID}-vernier-data" --versioning

# 2. Cloud SQL PostgreSQL 17 (Tier 2 zonal example; add --availability-type=REGIONAL for Tier 3 HA)
gcloud sql instances create vernier-pg \
  --database-version=POSTGRES_17 \
  --edition=ENTERPRISE \
  --tier=db-custom-1-3840 \
  --region="${REGION}" \
  --storage-type=SSD --storage-size=20 \
  --backup-start-time=03:00
gcloud sql databases create vernier --instance=vernier-pg
gcloud sql users create vernier --instance=vernier-pg --password="<STRONG_PASSWORD>"

# 3. Memorystore for Redis (Basic 1 GB for Tier 2; --tier=standard for Tier 3 HA)
gcloud redis instances create vernier-redis \
  --size=1 --region="${REGION}" --tier=basic --redis-version=redis_7_2
```
*(Note: attach Cloud SQL & Memorystore on the same VPC via Private Services Access, or run Cloud SQL Auth Proxy as a sidecar so database traffic never touches the public internet. For Memorystore, note `redis_7_2` supports Redis Streams + `XAUTOCLAIM` fully. Create GCS HMAC credentials under IAM → Service Accounts → HMAC keys for a dedicated least-privilege service account with `roles/storage.objectAdmin` **scoped strictly to `${PROJECT_ID}-vernier-data`**.)*

#### Step 5 — Store Secrets in GCP Secret Manager & Sync Into K8s

```bash
# Create secrets once in Secret Manager (never commit values):
echo -n "<fernet-key>"      | gcloud secrets create vernier-master-key --data-file=-
echo -n "<jwt-hex-32>"      | gcloud secrets create vernier-internal-jwt --data-file=-
echo -n "<svc-hex-32>"      | gcloud secrets create vernier-internal-svc --data-file=-
echo -n "<pg-asyncpg-dsn>"  | gcloud secrets create vernier-db-url --data-file=-
echo -n "<redis-url>"       | gcloud secrets create vernier-redis-url --data-file=-
echo -n "<gcs-hmac-access>" | gcloud secrets create vernier-s3-access --data-file=-
echo -n "<gcs-hmac-secret>" | gcloud secrets create vernier-s3-secret --data-file=-
echo -n "<openrouter-key>"  | gcloud secrets create vernier-llm-key --data-file=-
```
Then either:
- **Production (recommended):** Install **External Secrets Operator (ESO)** with Workload Identity and map those 8 keys into `vernier-core-secrets` and only the 4 Harness keys (`OMNI_DATABASE_URL`, `REDIS_URL`, `INTERNAL_SERVICE_TOKEN`, `LLM_API_KEY`) into `vernier-harness-secrets` so rotations propagate automatically.
- **Quick bootstrap:** Fetch them into `.env.core` / `.env.harness` locally and run the Workflow B `kubectl create secret ... --dry-run=client -o yaml | kubectl apply -f -` command from [§7](#workflow-b--secrets-via-envcore--envharness-closest-to-compose-env).

#### Step 6 — Create `values-gcp.yaml` & Deploy

```yaml
# values-gcp.yaml (pass alongside charts/vernier/values-prod.yaml)
images:
  core:
    repository: us-central1-docker.pkg.dev/my-vernier-prod/vernier/core
    digest: "sha256:<CORE_DIGEST>"
  harness:
    repository: us-central1-docker.pkg.dev/my-vernier-prod/vernier/harness
    digest: "sha256:<HARN_DIGEST>"
  sandbox:
    repository: us-central1-docker.pkg.dev/my-vernier-prod/vernier/sandbox
    digest: "sha256:<SBX_DIGEST>"

env:
  deploymentMode: "hosted"
  llmGatewayMode: "core"
  llmProvider: openrouter
  llmModel: openai/gpt-4.1-mini
  s3EndpointUrl: "https://storage.googleapis.com"
  s3Bucket: "my-vernier-prod-vernier-data"
  s3Region: "us-central1"
  s3UsePathStyle: "true"          # Required for GCS S3 XML interoperability
  s3AutoCreateBucket: "false"     # Bucket already created via gcloud

sandbox:
  runtimeClassName: gvisor        # Uses GKE Sandbox (verify Autopilot minimum resources below)
  resources:
    requests: { cpu: "500m", memory: "512Mi" }
    limits:   { cpu: "1000m", memory: "1Gi" }

ingress:
  blockInternalSnippet: true      # Requires ingress-nginx allow-snippet-annotations=true
  hosts:
    - host: vernier.yourdomain.com
      paths: [{ path: /, pathType: Prefix }]
  tls:
    - secretName: vernier-tls
      hosts: [vernier.yourdomain.com]
```

Deploy safely with Helm v4:
```bash
helm upgrade --install vernier ./charts/vernier \
  --namespace vernier --create-namespace \
  -f ./charts/vernier/values-prod.yaml \
  -f ./values-gcp.yaml \
  --rollback-on-failure --timeout 8m

helm test vernier --namespace vernier --logs
```

> **Note on `allow-snippet-annotations` in `ingress-nginx`:** Recent `ingress-nginx` releases disable `configuration-snippet` unless enabled (`--set controller.config.allow-snippet-annotations=true`). If you keep snippets disabled for stricter nginx hardening, leave `ingress.blockInternalSnippet: false` and rely on Core's fail-closed JWT + `X-Vernier-Service-Auth` checks (or expose `/internal/v1/*` on a dedicated internal port `8081` behind an internal-only `Service`).

### Managing & Slashing GCP Costs (Practical Playbook)

1. **Right-size `resources.requests` (not `limits`):** GKE Autopilot charges you for **Pod `requests`**. Inspect real usage with `kubectl -n vernier top pods` after a week and trim over-allocated CPU/RAM requests. Keep `sql.memory_limit <= 50%` of Core's memory *limit*.
2. **Use Spot Pods for `vernier-harness` and `vernier-worker` (~60–70% discount):** Because Vernier checkpoints every step to `run_checkpoints` and reclaims pending jobs via `XAUTOCLAIM`, Spot preemption is safe! Keep `vernier-core` on regular on-demand compute for consistent API latency. *(On GKE Autopilot, add `cloud.google.com/compute-class: spot` via nodeSelector/pod annotations; on Standard, schedule onto a Spot node pool.)*
3. **Avoid paying for managed HA in staging/dev:** Run `postgresql.enabled: true` + `redis.enabled: true` (in-cluster `StatefulSet`s on `pd-balanced`) for dev/staging and reserve Cloud SQL HA + Memorystore HA for production.
4. **Auto-pause non-prod nights & weekends (~65% savings):** Trigger a Cloud Scheduler job (or K8s `CronJob`) scaling staging Deployments to `0` at 8 PM and back to `1` at 8 AM (and stopping Cloud SQL via `gcloud sql instances patch vernier-pg --activation-policy=NEVER` when unused!).
5. **Control LLM token spend (usually the #1 bill):** Configure monthly org/project & per-user token/USD budgets, `max_steps`, `max_tokens_per_run`, and `allow_user_model_override` live in **Settings → Limits & Budgets** (`runtime_settings`, never YAML), and add cheaper allowlisted models in **Settings → Models & Providers** (with `config.llm.models.fast` as the bootstrap fast-tier default).
6. **Keep Artifact Registry, GCS & Cloud Logging lean:**
   - Set an Artifact Registry cleanup policy (keep last 5 tagged images, delete untagged digests > 30 days).
   - Add a GCS lifecycle rule deleting old noncurrent object versions after 30–90 days.
   - Add a Cloud Logging **exclusion filter** dropping repetitive `200 OK` `/healthz` and `/readyz` probe logs.
7. **Always set GCP Billing Budgets & Alerts** at 50%, 80%, and 100% of your monthly cap (Billing → Budgets & alerts) so runaway HPA scaling or forgotten clusters never surprise you.
8. **Clean teardown on GCP (stop all billing):** Use `uv run vernier cloud destroy` (and `audit` afterward) — see the complete ordered checklist in [§5 Environment C](#c-deployed--production-kubernetes-cleanup-ladder-gke-eks-aks):
   ```bash
   uv run vernier cloud destroy --provider gcp --project "${PROJECT_ID}" --region "${REGION}" \
     --cluster "${CLUSTER}" --disable-deletion-protection --delete-secrets --dry-run
   # Then check Compute Engine -> Disks / Static IPs / DNS records via:
   uv run vernier cloud audit --provider gcp --project "${PROJECT_ID}" --region "${REGION}"
   ```

---

## 9. Troubleshooting Runbook

| Symptom | Likely Cause | Fix |
| :--- | :--- | :--- |
| **`vernier-core`, `harness`, `worker` stuck at `Init:0/1`** | `wait-for-schema` waiting on `job/vernier-migrate-install` (or Postgres down / failed migration). | `kubectl -n vernier get jobs`; `kubectl -n vernier logs job/vernier-migrate-install`; verify `vernier-pg-0` is `1/1 Running` and `env.expectedSchemaVersion` equals `14`. |
| **Previous Helm install failed (`STATUS: failed`)** | First install timed out before completing. | `helm list -n vernier` → `helm uninstall vernier -n vernier` → fix cause → re-run `helm upgrade --install`. |
| **`curl http://127.0.0.1:8000/healthz` returns empty `200`** | `ingress-nginx` intercepts `/healthz` for its own controller check. | Expected. Probe `http://127.0.0.1:8000/readyz` externally or `http://vernier-core:8000/healthz` in-cluster. |
| **`vernier-core` `/readyz` returns `503`** | Postgres/Redis unreachable, stale worker heartbeat (`worker_age_seconds >= 60`), or `omniReadyzCheckLlm=true` failing. | Read the JSON body of `/readyz` (`db`, `worker`, `redis`, `llm`) and inspect `vernier-worker` logs. |
| **SSE timeline freezes or arrives in bursts** | Ingress buffering or 60s read timeout. | Confirm `proxy-buffering: "off"` and `proxy-read-timeout: "3600"` annotations on `Ingress` (or `timeoutSec: 3600` on GKE `BackendConfig`). |
| **`ImagePullBackOff` in local `kind`** | Image wasn't loaded into `kind`, or `pullPolicy: Always`. | `kind load docker-image vernier/{core,harness,sandbox}:dev --name vernier-local` and keep `pullPolicy: IfNotPresent`. |
| **Sandbox script fails (`Read-only file system` / timeout)** | Script wrote outside `/workspace` or `/tmp`, or attempted outbound network access. | Expected security enforcement. Update the skill to write outputs under `/workspace` (or `/workspace/out`). |
| **Pod `OOMKilled` (Exit Code `137`)** | DuckDB query or DataFrame exceeded container memory `limit`. | `kubectl -n vernier describe pod <pod>` → raise `limits.memory` or lower `config.runtime.sql.memory_limit` to `<= 50%` of container limit. |
| **Harness gets `401` / `403` / `503` on `/internal/v1/*`** | Mismatched `INTERNAL_SERVICE_TOKEN`, missing `INTERNAL_JWT_SECRET`, or `NetworkPolicy` blocking `:8000`. | Verify both secrets share exact `INTERNAL_SERVICE_TOKEN`; verify `INTERNAL_JWT_SECRET >= 32` chars on Core; inspect `vernier-harness-isolation` `NetworkPolicy`. |
| **Helm says `unknown flag: --atomic` or `--all`** | Helm v4 renamed/removed legacy v3 flags. | Use `--rollback-on-failure` (replaces `--atomic`) and `helm list -n vernier` (no `-a`/`--all`). |
| **PVC stuck in `Pending`** | Missing default `StorageClass` or cluster disk full. | `kubectl get storageclass` and `kubectl -n vernier describe pvc <name>`. |
| **GKE Autopilot rejects `vernier-sandbox` pod** | `gvisor` pods have stricter Autopilot resource minimums / supported configs. | Verify `runtimeClassName: gvisor` resources satisfy your GKE version's Autopilot minimum CPU/RAM, or inspect `describe pod` events. |

---

## 10. Production Security & Reliability Best Practices

1. **Enforce Pod Security Standards (`restricted`)**: Keep `runAsNonRoot: true`, `allowPrivilegeEscalation: false`, `readOnlyRootFilesystem: true`, `capabilities.drop: ["ALL"]`, `seccompProfile: RuntimeDefault`, and `automountServiceAccountToken: false`.
2. **Isolate Secrets by Blast Radius**: `OMNI_BI_MASTER_KEY`, `INTERNAL_JWT_SECRET`, and `S3_ACCESS_KEY`/`S3_SECRET_KEY` live **only** in `vernier-core-secrets` (Core + Worker + Migrate). `vernier-sandbox` holds **zero** secrets.
3. **Require `gVisor` (`runtimeClassName: gvisor`) in Multi-Tenant Prod**: Never execute untrusted third-party Tier B `scripts/` or `hooks/` on the bare Linux kernel.
4. **Keep `sql.memory_limit <= 50%` of Core Container RAM**: Prevents concurrent DuckDB queries from triggering `OOMKilled`.
5. **Default-Deny `NetworkPolicy` Everywhere**: `vernier-sandbox` gets `egress: []`; Core/Harness block RFC1918 and cloud metadata (`169.254.169.254/32`) egress. Note: stock `kind`'s `kindnet` CNI enforces basic rules unevenly; verify enforcement with the sandbox probe in [§6](#copy-pasteable-diagnostic-one-liners) and use Calico/Cilium or GKE Dataplane V2 in production.
6. **Automate Backups & Test Restores**: Enable Cloud SQL PITR + GCS bucket versioning, and test restores quarterly into a scratch namespace.
7. **Pin Immutable Image Digests (`@sha256:...`)**: Never deploy `:latest` or mutable `:dev` tags in production so `helm rollback` is 100% deterministic.

# Vernier v2.0 — Complete Kubernetes Guide (Local & Production)

This guide explains **every Kubernetes primitive** used by Vernier v2.0, how each resource interacts with `vernier-core`, `vernier-harness`, `vernier-sandbox`, and `vernier-worker`, and provides step-by-step instructions for running locally (`kind` / `k3d`) and in production with **Helm**, plus Day-2 how-tos, troubleshooting, and security best practices.

---

## 1. Kubernetes Glossary & How Each Concept Maps to Vernier

| Technical Term | Plain-English Definition | How Vernier Uses It |
| :--- | :--- | :--- |
| **Cluster** | A set of machines (Nodes) managed together by the Kubernetes control plane. | Local: a single-node `kind`/`k3d` cluster inside Docker. Prod: EKS, GKE, AKS, or self-managed kubeadm/k3s. |
| **Namespace** | A virtual cluster boundary isolating resources, secrets, and network policies. | All Vernier resources live in a dedicated namespace (e.g., `vernier` or `vernier-prod`). |
| **Pod** | The smallest deployable unit: one or more tightly coupled containers sharing network/storage. | Each replica of `vernier-core`, `vernier-harness`, `vernier-sandbox`, and `vernier-worker` runs in its own Pod. |
| **Deployment** | Declarative controller that keeps `N` stateless Pod replicas healthy and handles rolling updates. | Manages `vernier-core`, `vernier-harness`, `vernier-sandbox`, and `vernier-worker`. |
| **StatefulSet** | Controller for stateful workloads requiring stable network IDs and persistent disks. | Runs local/in-cluster **PostgreSQL (`pgvector`)**, **MinIO**, and **Redis** (replaced by managed cloud services such as RDS, S3, and ElastiCache/Memorystore in prod). |
| **Job / Helm Hook** | Runs a Pod to completion once and exits. | Runs `alembic upgrade head` automatically as a Helm `pre-install,pre-upgrade` hook before new API/Harness pods roll out. |
| **Service (`ClusterIP`)** | Stable internal DNS name and load balancer in front of a set of Pods. | `vernier-core:8000`, `vernier-sandbox:8090`, `vernier-pg:5432`, `vernier-redis:6379`, `vernier-minio:9000`. |
| **Ingress** | HTTP/HTTPS reverse proxy routing external browser traffic into internal Services with TLS. | Routes `https://vernier.example.com` -> `vernier-core:8000` (with SSE buffering disabled so live run streams flow smoothly). |
| **ConfigMap** | Non-sensitive key-value or file configuration mounted into Pods. | Mounts `config/runtime.yaml`, `config/llm.yaml`, `config/agents.yaml`, `config/access.yaml`, and `config/prompts/planner.yaml` read-only at `/config`. |
| **Secret** | Sensitive credentials stored base64-encoded (encrypted at rest via KMS / External Secrets in prod). | Split by least privilege: `vernier-core-secrets` (`OMNI_BI_MASTER_KEY`, DB URL), `vernier-harness-secrets` (`LLM_API_KEY`, internal JWT key). **Never mounted in `vernier-sandbox`.** |
| **PVC / PV** | PersistentVolumeClaim / PersistentVolume: durable storage surviving Pod restarts. | Backs PostgreSQL data, MinIO object storage, and Redis AOF persistence in local/self-hosted clusters. |
| **Probes (Liveness / Readiness / Startup)** | Periodic HTTP/TCP checks telling K8s when a Pod is alive vs. ready for traffic. | `/healthz` (Liveness: restart if hung), `/readyz` (Readiness: remove from Service if DB/Redis unreachable). |
| **HPA (HorizontalPodAutoscaler)** | Automatically scales Pod replicas up/down based on CPU, memory, or custom queue metrics. | Scales `vernier-harness` on Redis Streams (`vernier:jobs:harness:run`) pending lag via KEDA and `vernier-sandbox` on active execution slots. |
| **PDB (PodDisruptionBudget)** | Guarantees a minimum number of Pods stay available during node upgrades/drains. | Keeps `minAvailable: 1` for `vernier-core` and `vernier-harness` during maintenance. |
| **NetworkPolicy** | Pod-level firewall rules controlling which Pods can talk to which IPs/ports. | Enforces zero-trust: `vernier-sandbox` has **default-deny egress**; `vernier-harness` can reach Core, Postgres, Redis, Sandbox, and LLM API only. |
| **RuntimeClass (`gvisor`)** | Selects a stronger container sandbox kernel (`runsc`) instead of the shared Linux host kernel. | Applied to `vernier-sandbox` pods so untrusted community plugin scripts cannot escape the container kernel. |
| **Helm Chart / Values / Release** | Package manager for Kubernetes: templates (`charts/vernier/`) + environment overrides (`values-*.yaml`) installed as a versioned Release. | One chart deploys both local (`values-local.yaml`) and production (`values-prod.yaml`) with atomic upgrades and 1-command rollbacks. |

---

## 2. How Kubernetes Interacts With Vernier at Runtime

1. **Browser -> Ingress -> `vernier-core`**: A user opens Vernier and starts a run. Ingress routes `POST /v1/threads/{id}/runs` to any `vernier-core` replica. Core authenticates the user, checks the monthly token budget in Postgres, signs a short-lived `X-Vernier-Principal` JWT, persists the run, and appends a job entry to the Redis Stream `vernier:jobs:harness:run`.
2. **Redis Streams -> `vernier-harness`**: An idle `vernier-harness` pod claims the entry via `XREADGROUP`, loads the hot-cached Level-0 Skill Index and frozen Memory Snapshot from Postgres, and enters the checkpointed agent loop.
3. **Harness -> Core Internal RPC**: When the LLM calls `duckdb_sql`, `doc_search`, or `web_fetch`, Harness sends the request + `X-Vernier-Principal` to `http://vernier-core:8000/internal/v1/tools/execute`. Core runs `sql_guard`, opens an ephemeral `:memory:` DuckDB over Silver Parquet from MinIO/S3, and returns the redacted result.
4. **Harness -> `vernier-sandbox` (Community Plugin Scripts)**: When an active Claude Code skill runs `scripts/analyze.py`, Harness dispatches to `http://vernier-sandbox:8090/exec`. A warm gVisor sandbox pod mounts the immutable plugin tarball read-only from MinIO/S3, executes the script with zero secrets and no network access, returns outputs, and wipes `/workspace`.
5. **Live SSE Across Multiple Replicas**: Every step publishes a `RunEvent` to Postgres + Redis Pub/Sub `vernier:events:run:<run_id>`. Even if the browser's SSE connection hits `vernier-core` Replica 2 while `vernier-harness` Replica 4 is running the job, events stream in real time with gapless `Last-Event-ID` replay.
6. **Runtime Skill Hot-Reload**: Installing a new plugin via `POST /v1/plugins/install` uploads the bundle to MinIO/S3, writes metadata to Postgres, and broadcasts `vernier:control:plugins:reloaded` on Redis Pub/Sub. Every `vernier-harness` pod reloads its catalog immediately—zero pod restarts.

---

## 3. Local Kubernetes Setup (`kind` + Docker + Helm)

### Prerequisites
- Docker Desktop / OrbStack / Colima (allocate at least **6 GB RAM** and **4 CPUs**)
- `kubectl`, `helm` (v3.14+), and `kind` (or `k3d`)

### Step 1 — Create a Local `kind` Cluster with Ingress Support

```yaml
# kind-config.yaml
kind: Cluster
apiVersion: kind.x-k8s.io/v1alpha4
nodes:
  - role: control-plane
    kubeadmConfigPatches:
      - |
        kind: InitConfiguration
        nodeRegistration:
          kubeletExtraArgs:
            node-labels: "ingress-ready=true"
    extraPortMappings:
      - containerPort: 80
        hostPort: 8080
        protocol: TCP
      - containerPort: 443
        hostPort: 8443
        protocol: TCP
```

```bash
kind create cluster --name vernier-local --config kind-config.yaml
kubectl apply -f https://raw.githubusercontent.com/kubernetes/ingress-nginx/main/deploy/static/provider/kind/deploy.yaml
kubectl wait --namespace ingress-nginx --for=condition=ready pod --selector=app.kubernetes.io/component=controller --timeout=120s
```

### Step 2 — Build Docker Images & Load Into `kind`

```bash
docker build -f Dockerfile.core    -t vernier/core:dev .
docker build -f Dockerfile.harness -t vernier/harness:dev .
docker build -f Dockerfile.sandbox -t vernier/sandbox:dev .

kind load docker-image vernier/core:dev vernier/harness:dev vernier/sandbox:dev --name vernier-local
```

### Step 3 — Create Namespace & Local Secrets

```bash
kubectl create namespace vernier

# Generate a Fernet master key and internal JWT signing secret
MASTER_KEY=$(python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())")
INTERNAL_JWT_KEY=$(openssl rand -hex 32)

kubectl -n vernier create secret generic vernier-core-secrets \
  --from-literal=OMNI_BI_MASTER_KEY="$MASTER_KEY" \
  --from-literal=INTERNAL_JWT_SECRET="$INTERNAL_JWT_KEY" \
  --from-literal=DATABASE_URL="postgresql+asyncpg://vernier:vernier@vernier-pg:5432/vernier" \
  --from-literal=S3_ACCESS_KEY="minioadmin" \
  --from-literal=S3_SECRET_KEY="minioadmin"

kubectl -n vernier create secret generic vernier-harness-secrets \
  --from-literal=INTERNAL_JWT_SECRET="$INTERNAL_JWT_KEY" \
  --from-literal=LLM_API_KEY="${LLM_API_KEY:-ollama}" \
  --from-literal=DATABASE_URL="postgresql+asyncpg://vernier:vernier@vernier-pg:5432/vernier"
```

### Step 4 — Deploy With Helm (`values-local.yaml`)

```bash
helm upgrade --install vernier ./charts/vernier \
  --namespace vernier \
  -f ./charts/vernier/values-local.yaml \
  --wait --timeout 5m
```

Verify everything is healthy:

```bash
kubectl -n vernier get pods,svc,ingress
# Open http://localhost:8080 (or port-forward directly):
kubectl -n vernier port-forward svc/vernier-core 8000:8000
```

---

## 4. Production Deployment Guide (Helm + Cloud K8s)

### Key Differences in `values-prod.yaml`

```yaml
core:
  replicas: 2
  resources:
    requests: { cpu: "500m", memory: "1Gi" }
    limits:   { cpu: "2000m", memory: "2Gi" }
  pdb: { minAvailable: 1 }

harness:
  replicas: 2
  hpa:
    enabled: true
    minReplicas: 2
    maxReplicas: 10
    targetCPUUtilizationPercentage: 70
  resources:
    requests: { cpu: "250m", memory: "512Mi" }
    limits:   { cpu: "1000m", memory: "1Gi" }

sandbox:
  replicas: 3
  runtimeClassName: gvisor          # Hard kernel isolation for community scripts
  hpa:
    enabled: true
    minReplicas: 3
    maxReplicas: 15
  resources:
    requests: { cpu: "250m", memory: "512Mi" }
    limits:   { cpu: "1000m", memory: "1Gi" }

worker:
  replicas: 2
  resources:
    requests: { cpu: "500m", memory: "1Gi" }
    limits:   { cpu: "2000m", memory: "1536Mi" }

# Disable in-cluster stateful subcharts; use managed RDS/CloudSQL + S3/GCS
postgresql: { enabled: false }
minio:      { enabled: false }
redis:      { enabled: false }  # Use managed ElastiCache / Memorystore / Redis Sentinel in prod

ingress:
  enabled: true
  className: nginx
  annotations:
    cert-manager.io/cluster-issuer: letsencrypt-prod
    nginx.ingress.kubernetes.io/proxy-buffering: "off"        # REQUIRED for SSE streaming
    nginx.ingress.kubernetes.io/proxy-read-timeout: "3600"    # Keep long SSE streams open
    nginx.ingress.kubernetes.io/proxy-body-size: "200m"       # Match upload_max_mb
  hosts:
    - host: vernier.yourdomain.com
      paths: [{ path: /, pathType: Prefix }]
  tls:
    - secretName: vernier-tls
      hosts: [vernier.yourdomain.com]

networkPolicy:
  enabled: true
```

### Production Upgrade Workflow

```bash
# 1. Diff changes before applying (requires helm-diff plugin)
helm diff upgrade vernier ./charts/vernier -n vernier-prod -f values-prod.yaml

# 2. Atomic upgrade (runs Alembic pre-upgrade Job hook; auto-rolls back on failure)
helm upgrade --install vernier ./charts/vernier \
  --namespace vernier-prod --create-namespace \
  -f values-prod.yaml \
  --atomic --timeout 8m
```

---

## 5. Day-2 Operations How-Tos

- **Install or update a Claude Code / Hermes skill at runtime (zero restarts)**:
  ```bash
  curl -X POST https://vernier.yourdomain.com/v1/plugins/install \
    -H "X-API-Key: $OMNI_API_KEY" \
    -F "file=@my-plugin.zip"
  # Verify all Harness pods picked up the new bundle hash:
  kubectl -n vernier-prod logs -l app=vernier-harness --tail=20 | grep "plugin.reloaded"
  ```
- **Scale Harness independently during a bulk research surge**:
  ```bash
  kubectl -n vernier-prod scale deployment/vernier-harness --replicas=6
  ```
- **Run `omni-bi doctor` inside the cluster**:
  ```bash
  kubectl -n vernier-prod exec -it deploy/vernier-core -- omni-bi doctor
  ```
- **Update `config/*.yaml` without rebuilding images**:
  Edit values in Helm -> `helm upgrade vernier ...` -> ConfigMap updates -> restart only affected pods (`kubectl -n vernier-prod rollout restart deploy/vernier-harness`).
- **Instant Helm rollback**:
  ```bash
  helm history vernier -n vernier-prod
  helm rollback vernier <REVISION> -n vernier-prod --wait
  ```

---

## 6. Troubleshooting Runbook

| Symptom | Likely Cause | Diagnostic Commands & Fix |
| :--- | :--- | :--- |
| **`vernier-core` fails `/readyz` (503)** | Postgres unreachable, Redis down, or `OMNI_READYZ_REQUIRE_WORKER=true` with stale worker heartbeat. | `kubectl -n vernier exec deploy/vernier-core -- curl -s localhost:8000/readyz` -> check `db`, `worker`, `llm` fields. Inspect `vernier-worker` logs. |
| **SSE timeline freezes or arrives in bursts** | Ingress controller is buffering HTTP responses or closing idle streams at 60s. | Verify `proxy-buffering: "off"` and `proxy-read-timeout: "3600"` annotations on the Ingress resource. |
| **`ImagePullBackOff` in local `kind`** | Image was built in Docker but not loaded into `kind`, or `imagePullPolicy` is `Always`. | Run `kind load docker-image vernier/core:dev --name vernier-local` and set `imagePullPolicy: IfNotPresent` in `values-local.yaml`. |
| **Sandbox script fails with `Operation not permitted` or `Read-only file system`** | Script tried to write outside `/workspace` or `/tmp`, or tried to open a blocked network socket. | Expected security enforcement. Inspect `kubectl -n vernier logs -l app=vernier-sandbox`. Update the skill to write outputs to `/workspace` or grant explicit plugin egress allowlist if justified. |
| **Pod `OOMKilled` (Exit Code 137)** | Large DuckDB query or Pandera DataFrame exceeded container memory limit. | `kubectl -n vernier describe pod <pod>` -> check `Last State: OOMKilled`. Ensure `config/runtime.yaml` `sql.memory_limit` is <= 50% of the pod's K8s memory limit. |
| **Alembic `pre-upgrade` Job fails / hangs** | Long-running query holding a schema lock or invalid migration state. | `kubectl -n vernier logs job/vernier-migrate`. Check `pg_stat_activity` for blocking locks; delete failed job and re-run `helm upgrade`. |
| **Harness pod cannot reach Core `/internal/v1/*`** | `NetworkPolicy` blocking pod-to-pod traffic or mismatched `INTERNAL_JWT_SECRET`. | Test connectivity: `kubectl -n vernier exec deploy/vernier-harness -- curl -i http://vernier-core:8000/healthz`. Verify both secrets share the exact `INTERNAL_JWT_SECRET`. |
| **PVC stuck in `Pending`** | Local cluster has no default StorageClass or disk is full. | `kubectl get storageclass` and `kubectl -n vernier describe pvc <name>`. |

---

## 7. Production Security & Reliability Best Practices

1. **Enforce Pod Security Standards (`restricted`)**: Set `runAsNonRoot: true`, `allowPrivilegeEscalation: false`, `readOnlyRootFilesystem: true`, `capabilities.drop: ["ALL"]`, and `automountServiceAccountToken: false` on `vernier-harness` and `vernier-sandbox`.
2. **Isolate Secrets by Blast Radius**: Use External Secrets Operator (AWS Secrets Manager / GCP Secret Manager / Vault) to inject `OMNI_BI_MASTER_KEY` only into `vernier-core` and `vernier-worker`. Never inject any secret into `vernier-sandbox`.
3. **Require `gVisor` (or Kata) for Community Plugins**: Never run Tier B third-party `scripts/` or `hooks/` on the bare host Linux kernel in multi-tenant production clusters.
4. **Always Set Requests & Limits + DuckDB Headroom**: Keep `sql.memory_limit` strictly below 50% of `vernier-core`'s container memory limit to prevent OOM kills under concurrent queries.
5. **Enable `NetworkPolicy` Default-Deny**: Allow `vernier-sandbox` zero egress by default; restrict `vernier-core` egress to public IPs only (paired with `SafeFetcher` DNS checks); allow `vernier-harness` egress only to `vernier-core`, `vernier-sandbox`, Postgres, Redis, and configured LLM endpoints.
6. **Automate Backups & Test Restores**: Enable automated PITR snapshots on managed PostgreSQL, enable S3 bucket versioning on `bronze/` and `silver/`, and test `omni-bi restore` quarterly in a staging namespace.
7. **Pin Immutable Image Digests**: In `values-prod.yaml`, reference images by `@sha256:...` digest rather than `:latest` so rollbacks are 100% deterministic.

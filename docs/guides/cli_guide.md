# Vernier Unified CLI Guide (`vernier` / `omni-bi`)

Vernier ships **one unified Python CLI** (built with Typer; zero bash wrapper scripts required) exposed under two identical entry points:

- **`vernier`** — recommended shorthand for local, Kubernetes, and cloud operations
- **`omni-bi`** — fully backward-compatible alias pointing to the exact same command tree

Run commands via `uv run vernier ...` (or `vernier ...` once `.venv/bin` is on your `PATH`).

```mermaid
flowchart TB
    CLI["vernier / omni-bi"]
    CLI --> APP["App & Data Commands\nversion, init, doctor, serve, worker,\nplugins, ingest, schema, backup, restore"]
    CLI --> DOM["Domain Groups\nsemantic (import/export)\nadmin (create-user, set-role, set-budget, export-audit)"]
    CLI --> CMP["compose\nup | stop | restart | down | status | logs | backup | clean | smoke"]
    CLI --> K8S["k8s\nup | resume | pause | stop-cluster | secrets sync |\nupgrade | rollback | status | queues | logs |\nuninstall | wipe | delete-cluster | smoke"]
    CLI --> CLD["cloud\ninit | push | values | secrets | deploy |\npause | resume | audit | uninstall | destroy"]
```

---

## Global Safety Guarantees

1. **`--dry-run` everywhere:** Every `compose`, `k8s`, and `cloud` command accepts `--dry-run`, printing the exact ordered argv commands without mutating containers, clusters, files, or cloud resources.
2. **Secret redaction:** Secret literals passed via `--from-literal=...`, `--password=...`, or stdin (`gcloud secrets ... --data-file=-`) are automatically masked as `<REDACTED>` in dry-run and verbose output.
3. **No `shell=True`:** External binaries (`docker`, `kind`, `kubectl`, `helm`, `gcloud`) run via explicit argv lists. Image preloading into `kind` streams directly via Python pipe (`docker save | docker exec -i ... ctr images import -`) with zero `/tmp` temp-file bloat.
4. **Destructive guards:** Commands that erase volumes, PVCs, namespaces, clusters, or cloud infrastructure print an itemized blast-radius list and require interactive confirmation — or explicit `--yes` in non-interactive CI shells (refusing otherwise).

---

## 1. Local Docker Compose (`vernier compose`)

| Subcommand | Purpose | Key Flags |
| :--- | :--- | :--- |
| `vernier compose up` | Start Compose stack & wait for `/readyz` | `--profile search\|docs\|actions`, `--build/--no-build`, `--with-smoke`, `--dry-run` |
| `vernier compose stop` | Pause containers safely (data & containers kept) | `--profile`, `--dry-run` |
| `vernier compose restart` | Restart all or named services (reload `config/*.yaml`) | `[services...]`, `--dry-run` |
| `vernier compose down` | Stop & remove containers/networks (volumes **kept** unless `--wipe-data`) | `--wipe-data`, `--clean-images`, `--drop-docling`, `--include-local-dir`, `--yes`, `--dry-run` |
| `vernier compose status` | Show `ps`, port `8000`, `/readyz`, and matching volumes | `--json`, `--dry-run` |
| `vernier compose logs` | Tail service logs | `[services...]`, `--tail N`, `--follow`, `--dry-run` |
| `vernier compose backup` | Run `omni-bi backup` + copy `/data/backups` + `pg_dump` | `--out DIR`, `--skip-db`, `--dry-run` |
| `vernier compose clean` | Reclaim Vernier images & optional Docling/build cache | `--drop-docling`, `--prune-builder`, `--yes`, `--dry-run` |
| `vernier compose smoke` | Run shared Python smoke suite (isolation, hot-reload, PDF/DOCX, Phase 5) | `--base-url`, `--api-key`, `--admin-email`, `--admin-password`, `--skip-phase5`, `--dry-run` |

### Compose Examples

```bash
# Preview startup with SearXNG & Docling profiles + smoke check (changes nothing)
uv run vernier compose up --profile search --profile docs --with-smoke --dry-run

# Start core stack and verify end-to-end
uv run vernier compose up --build --with-smoke

# Back up artifacts and PostgreSQL before upgrading or wiping
uv run vernier compose backup --out ./backups

# Pause safely vs. remove containers (keeps DB/MinIO/Redis volumes)
uv run vernier compose stop
uv run vernier compose down

# DESTRUCTIVE: wipe all Compose volumes + local ./data + built images + Docling cache
uv run vernier compose down --wipe-data --include-local-dir --clean-images --drop-docling --dry-run
uv run vernier compose down --wipe-data --include-local-dir --clean-images --drop-docling
```

---

## 2. Local `kind` + Helm & Remote Kubernetes (`vernier k8s`)

| Subcommand | Purpose | Key Flags |
| :--- | :--- | :--- |
| `vernier k8s up` | Create/reuse `kind`, install `ingress-nginx`, build/load images, create split secrets, deploy Helm | `--cluster`, `--namespace`, `--values`, `--skip-build`, `--no-load`, `--preload-docling`, `--harness-replicas N`, `--with-smoke`, `--dry-run` |
| `vernier k8s resume` | Restart stopped `kind` node & scale StatefulSets/Deployments back up | `--cluster`, `--namespace`, `--harness-replicas N`, `--dry-run` |
| `vernier k8s pause` | Scale app Deployments to `0` (keeps PVCs & cluster) | `--include-stateful`, `--namespace`, `--dry-run` |
| `vernier k8s stop-cluster` | Stop `kind` Docker node container (frees CPU/RAM; preserves disk) | `--cluster`, `--dry-run` |
| `vernier k8s secrets sync` | Create or rotate `vernier-core-secrets` & `vernier-harness-secrets` | `--core-env`, `--harness-env`, `--llm-key-stdin`, `--restart`, `--dry-run` |
| `vernier k8s upgrade` | Safe Helm v4 upgrade with `--rollback-on-failure` | `-f FILE`, `--set k=v`, `--timeout`, `--dry-run` |
| `vernier k8s rollback` | Show Helm history or roll back to a revision | `[REVISION]`, `--namespace`, `--release`, `--dry-run` |
| `vernier k8s status` | Show Helm release, pods, PVCs, Ingress, `/readyz`, optional queues/logs | `--queues`, `--logs`, `--tail N`, `--dry-run` |
| `vernier k8s queues` | Inspect Redis Stream depths/DLQ & Postgres `schema_version`/runs/batches | `--namespace`, `--dry-run` |
| `vernier k8s logs` | Tail logs for `core`, `worker`, `harness`, `sandbox`, `searxng`, or `docling` | `--tail N`, `--previous`, `--follow`, `--dry-run` |
| `vernier k8s uninstall` | `helm uninstall` only (keeps PVCs, Secrets, Namespace, `ingress-nginx`) | `--namespace`, `--release`, `--dry-run` |
| `vernier k8s wipe` | DESTRUCTIVE: uninstall Helm + delete all PVCs (optional `--purge-namespace`) | `--purge-namespace`, `--yes`, `--dry-run` |
| `vernier k8s delete-cluster` | DESTRUCTIVE: delete local `kind` cluster (+ optional `--clean-images`) | `--cluster`, `--clean-images`, `--yes`, `--dry-run` |
| `vernier k8s smoke` | Run `helm test` + shared Python smoke suite | `--base-url`, `--api-key`, `--admin-email`, `--admin-password`, `--skip-phase5`, `--dry-run` |

### Kubernetes Examples

```bash
# Preview full local kind bootstrap (including 2 Harness replicas + smoke test)
uv run vernier k8s up --harness-replicas 2 --with-smoke --dry-run

# First-time local deploy + smoke check
uv run vernier k8s up --with-smoke

# Re-deploy after chart/values edits only (skip Docker build/load)
uv run vernier k8s up --skip-build --no-load

# Inspect status, queue lag, and Harness logs
uv run vernier k8s status --queues --logs --tail 40

# Rotate split least-privilege secrets from 0600 env files (values redacted)
uv run vernier k8s secrets sync --core-env .env.core --harness-env .env.harness --dry-run

# Pause app vs. stop kind node vs. fast resume
uv run vernier k8s pause --include-stateful
uv run vernier k8s stop-cluster
uv run vernier k8s resume

# Full local wipe (release + PVCs + Secrets + Namespace) & delete kind cluster
uv run vernier k8s wipe --purge-namespace --dry-run
uv run vernier k8s delete-cluster --clean-images
```

---

## 3. Cloud Kubernetes (`vernier cloud`)

Full end-to-end execution is built for **GCP GKE** (Artifact Registry, GKE Autopilot, `ingress-nginx`, `cert-manager`, Cloud SQL PG 17, Memorystore Redis, versioned GCS bucket, Secret Manager). Passing `--provider eks` or `--provider aks` outputs validated blueprint command plans without mutating cloud resources.

| Subcommand | Purpose | Key Flags |
| :--- | :--- | :--- |
| `vernier cloud init` | Provision cluster, registry, PG 17, Redis, bucket, ingress add-ons | `--provider gcp\|eks\|aks`, `--project`, `--region`, `--cluster`, `--tier staging\|team\|ha`, `--dry-run` |
| `vernier cloud push` | Build/push 3 images & capture immutable `@sha256` digests | `--project`, `--region`, `--tag`, `--write-values FILE`, `--dry-run` |
| `vernier cloud values` | Generate cloud Helm override YAML (`hosted` or `self_hosted`) | `--provider`, `--project`, `--region`, `--domain`, `--deployment-mode`, `--out FILE` |
| `vernier cloud secrets` | Push secrets to GCP Secret Manager via stdin (never prints plaintext) | `--project`, `--core-env`, `--harness-env`, `--generate-missing`, `--write-env`, `--dry-run` |
| `vernier cloud deploy` | Helm v4 `--rollback-on-failure` deploy/upgrade + optional smoke check | `-f values-gcp.yaml`, `--base-values`, `--with-smoke`, `--dry-run` |
| `vernier cloud pause` | HPA-safe cost pause (lowers `minReplicas`, scales to `0`, stops Cloud SQL) | `--db-instance`, `--namespace`, `--dry-run` |
| `vernier cloud resume` | Starts Cloud SQL and restores Deployment/HPA replicas | `--db-instance`, `--replicas N`, `--dry-run` |
| `vernier cloud audit` | List remaining billable resources (disks, static IPs, LBs, SQL, Redis, buckets) | `--project`, `--region`, `--dry-run` |
| `vernier cloud uninstall` | `helm uninstall` (+ optional `--addons`), listing resources **not** deleted | `--addons`, `--dry-run` |
| `vernier cloud destroy` | DESTRUCTIVE: ordered zero-billing teardown + automatic orphan `audit` | `--project`, `--cluster`, `--db-instance`, `--redis-instance`, `--bucket`, `--disable-deletion-protection`, `--delete-secrets`, `--yes`, `--dry-run` |

### Cloud Examples

```bash
# Preview GCP team-tier provisioning
uv run vernier cloud init --provider gcp --project my-vernier-prod --region us-central1 --tier team --dry-run

# Build, push, capture immutable digests, and emit values-gcp.yaml
uv run vernier cloud push --provider gcp --project my-vernier-prod --region us-central1 --tag v2.1.0 --write-values values-gcp.yaml --dry-run

# Generate & push encrypted keys into GCP Secret Manager (zero plaintext printed)
uv run vernier cloud secrets --provider gcp --project my-vernier-prod --core-env .env.core --generate-missing --dry-run

# Deploy safely with Helm v4 rollback-on-failure
uv run vernier cloud deploy --provider gcp --values values-gcp.yaml --with-smoke --dry-run

# Overnight staging cost pause / resume
uv run vernier cloud pause --provider gcp --db-instance vernier-pg --dry-run
uv run vernier cloud resume --provider gcp --db-instance vernier-pg --replicas 2 --dry-run

# Ordered zero-billing teardown + automatic orphan resource check
uv run vernier cloud destroy --provider gcp --project my-vernier-prod --region us-central1 \
  --cluster vernier-gke --disable-deletion-protection --delete-secrets --dry-run

# AWS EKS / Azure AKS blueprint plans
uv run vernier cloud init --provider eks --project my-aws --region us-east-1 --cluster vernier-eks --dry-run
uv run vernier cloud init --provider aks --project my-rg --region eastus --cluster vernier-aks --dry-run
```

---

## 4. Core Application, Semantic & Admin Commands

All existing `omni-bi` commands work identically under `vernier`:

- `vernier version`, `vernier init`, `vernier doctor`, `vernier serve`, `vernier worker`
- `vernier plugins`, `vernier ingest`, `vernier schema`, `vernier backup`, `vernier restore`
- `vernier semantic import|export`
- `vernier admin create-user|set-role|set-budget|export-audit`

See [Kubernetes Local & Production Guide](../operations/kubernetes_local_and_prod_guide.md) for architecture deep dives and raw `kubectl` / `helm` / `gcloud` / `docker` equivalents.

# Vernier v1.2 — Self-Hosted Deployment Strategies, Cost-Benefit Playbook & Maintainer DX

**Status:** Operational & Maintainer Guide  
**Goal:** Give self-hosters a predictable, cost-effective path from a \$5 solo VPS to a multi-user team server, while giving developers and maintainers a one-command build, test, and release workflow.

---

## 1. Deployment Tiers & Cost-Benefit Breakdown

| Tier | Infrastructure | Monthly Infra Cost | Best For | Pros | Trade-offs |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **1. Solo VPS** | 4 GB RAM / 2 vCPU VPS + Compose `default` + `--profile search` + `--profile tls` (Caddy) + SQLite/Litestream | \$5–\$12 / mo | Individuals, researchers, homelabs (1–3 users) | Lowest cost, 10-min setup, zero external DB ops | Single-node SQLite; Docling OCR disabled unless 8 GB RAM |
| **2. Team Compose (Recommended)** | 8–16 GB RAM / 4 vCPU VPS + Compose `--profile team` (Postgres/pgvector) + `--profile search` + `--profile docs` + `--profile actions` (n8n) | \$20–\$45 / mo | Startups, research/analyst teams (5–30 users) | Full feature set (multi-user RBAC, Docling PDFs, n8n workflows) at ~1/10th SaaS BI cost | Requires periodic OS/Docker patching and automated backup verification |
| **3. Coolify / Dokploy PaaS** | Self-hosted PaaS (Coolify/Dokploy) or Railway/Fly.io + Managed Postgres + S3 backups | \$35–\$80 / mo | Teams wanting Git-push deploys and zero reverse-proxy/TLS upkeep | 5-min UI deploy, built-in TLS, logs, and one-click rollbacks | Higher monthly cost than raw VPS |
| **4. Kubernetes / Helm** | Managed K8s + CloudNativePG + S3/MinIO + Authentik/Keycloak + Prometheus/Grafana | \$150–\$400+ / mo | Enterprises (50+ users, strict HA/SLA) | Horizontal worker autoscaling, PITR, enterprise SSO | Significant DevOps maintenance overhead |

### LLM Operating Cost Optimization (Dual-Model Routing)
Configuring `config/llm.yaml` with a **primary model** (synthesis/planning) and a **fast model** (ontology triple extraction + rolling thread compression) reduces API token spend by **55%–70%**:
- **Zero-API-Cost Local Mode:** Ollama `qwen2.5:7b` (primary) + `qwen2.5:3b` (fast) + `nomic-embed-text` on a GPU workstation or Apple Silicon host (\$0 variable cost).
- **Hybrid Value Mode (Best Quality/Cost):** Frontier/mid-tier API via OpenRouter for `primary` (~20% of calls) + cheap/local `fast` model for extraction/compression (~80% of calls).

---

## 2. Production Reverse Proxy & Auto-HTTPS (`--profile tls`)

Add an optional `caddy` service to `compose.yaml` and a minimal `deploy/Caddyfile` so self-hosters get automatic Let's Encrypt HTTPS with zero Nginx boilerplate:

```caddyfile
{$VERNIER_DOMAIN:localhost} {
    encode zstd gzip
    reverse_proxy vernier-api:8000 {
        # Flush SSE streams immediately without buffering
        flush_interval -1
    }
}
```

*(Note: `flush_interval -1` is mandatory so Vernier's live SSE `research_plan_ready`, `facet_completed`, and `report_patched` events stream without proxy buffering.)*

---

## 3. Developer & Maintainer Experience (DX / MX)

### 3.1 Single-Entrypoint `Justfile` (Root)
Eliminate memorized commands across Python, Node, Alembic, and Docker:

```makefile
set dotenv-load

# Start backend + frontend hot-reload locally
dev:
    uv run omni-bi serve --reload & cd web && npm run dev

# Start background worker locally
worker:
    uv run omni-bi worker

# Run full lint, typecheck, and unit tests (backend + frontend)
check:
    uv run ruff check src/ tests/
    uv run pyright src/
    uv run pytest
    cd web && npm run typecheck && npm run lint && npm run test

# Interactive first-time setup
init:
    uv run omni-bi init

# Verify environment, DB, worker, LLM, and security posture
doctor:
    uv run omni-bi doctor

# Build and start Team Compose stack
up-team:
    docker compose --profile team --profile search --profile actions up -d --build
```

### 3.2 Automated Multi-Arch Container Publishing (`.github/workflows/release.yml`)
Publish pre-built `linux/amd64` and `linux/arm64` images to `ghcr.io/tanjeetsarkar/vernier` on every `v*` git tag so self-hosters on ARM VPSes (Hetzner CAX, Oracle Ampere, Raspberry Pi 5) deploy in seconds via `docker compose pull && docker compose up -d` without compiling Vite/Python on the server.

### 3.3 Safe Upgrade & Rollback Protocol
1. Run `omni-bi backup --out /backups/pre-upgrade` before pulling a new image.
2. `compose.yaml`'s `migrate` service automatically runs `alembic upgrade head` before `vernier-api` and `vernier-worker` start.
3. `vernier-api` only becomes healthy when `/readyz` passes (DB + worker heartbeat verified).
4. If an upgrade fails, roll back the image tag and restore the backup snapshot with `omni-bi restore --in /backups/pre-upgrade/<archive>.tar.zst`.

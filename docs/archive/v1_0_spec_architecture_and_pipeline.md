# Vernier v1.0 — Technical Architecture & Resilient Data Pipeline Specification

**Status:** Normative Build Specification  
**Target Codebase:** `tanjeetsarkar/vernier` (`src/omni_bi/`, `web/`, root deployment files)  
**Target Audience:** Implementation engineers and low-reasoning coding models (Helium / Hydrogen class). Follow every contract, file path, and type signature verbatim.

---

## 1. Non-Negotiable Architectural Invariants (Anti-Drift Rules)

Every contributor and coding model MUST obey these invariants. Do not deviate or invent alternative libraries.

1. **Preserve Existing Abstractions:** Keep `MetadataStore` and `AnalyticsStore` protocols in `src/omni_bi/store/base.py`. Add new storage capabilities by extending these protocols and implementing them in `sqlite_*` and `postgres_*` modules.
2. **Read-Only DuckDB in FastAPI:** The API process (`vernier-api`) MUST ONLY open DuckDB in `read_only=True` mode when querying Silver/Gold Parquet snapshots. Only `vernier-worker` writes Parquet files or updates catalog tables.
3. **Immutable Bronze Landing:** Every ingested file, RSS payload, or fetched web page MUST be persisted first into `data/blobs/` addressed by SHA-256 `content_hash` before any parsing or transformation.
4. **Mandatory Visual Output:** Every completed research run MUST emit at least one `create_view` tool call producing a valid `ViewSpec` (chart, table, kpi_strip, comparison_matrix, graph, or brief). Plain-text-only runs are a contract violation and trigger a deterministic fallback visualizer.
5. **Search-First, Organize-Then-Visualize:** When a user query cannot be answered by existing project datasets or documents, the harness MUST automatically: (a) run web search/fetch via `net/` (respecting `egress.py` and `politeness.py`), (b) extract and structure the findings into a temporary or project-scoped dataset/document set, and (c) generate a `ViewSpec` from that organized data.
6. **SHA-256 Bound HITL Actions:** All external side-effecting actions (`export_report`, `webhook`, `trigger_workflow`, `notify`) MUST pass through `ApprovalRequest` bound to the SHA-256 digest of exact JSON arguments. Never auto-execute side effects without explicit approval unless a user-approved schedule explicitly opts in.
7. **Self-Hosted Zero-Lock-In:** All services MUST run via `docker compose up` with zero proprietary cloud dependencies. Default profile MUST run within 4 GB RAM.

---

## 2. Target Repository Layout (Additions & Changes)

Only create or modify files inside these paths:

```text
vernier/
├── Dockerfile                          # NEW: Multi-stage build (Node Vite -> Python 3.12 uv)
├── compose.yaml                        # NEW: Profile-based self-hosted stack
├── alembic.ini                         # NEW: Schema migrations (SQLite + Postgres)
├── alembic/                            # NEW: Migration scripts
├── src/omni_bi/
│   ├── worker/                         # NEW: Isolated background execution
│   │   ├── __init__.py
│   │   ├── queue.py                    # Durable job queue interface (SQLite/Postgres/Redis)
│   │   ├── runner.py                   # Worker loop with retries, backoff, circuit breaker
│   │   └── tasks.py                    # Ingestion, Docling parse, Transform, Watch tasks
│   ├── pipeline/                       # NEW: Medallion data engineering layer
│   │   ├── __init__.py
│   │   ├── models.py                   # PipelineRun, QualityReport, DlqRecord, SyncSchedule
│   │   ├── quality.py                  # Pandera schema & null/drift validation gate
│   │   ├── medallion.py                # Bronze blob -> Silver Parquet -> Gold DuckDB view
│   │   └── dlq.py                      # Dead-Letter Queue persistence & replay
│   ├── plugins/
│   │   ├── ingestors/
│   │   │   ├── dlt_connector.py        # NEW: dlt-backed incremental connector plugin
│   │   │   ├── docling_parser.py       # NEW: Docling HTTP client for PDF/DOCX/tables
│   │   │   ├── local_dataset.py        # UPDATE: Route through Medallion Bronze->Silver
│   │   │   ├── rss_news.py             # UPDATE: Add ETag/Last-Modified incremental state
│   │   │   └── web_url.py              # UPDATE: Add circuit breaker + backoff
│   │   └── actions/
│   │       ├── trigger_workflow.py     # NEW: Signed webhook/API bridge to n8n / Windmill
│   │       └── notify.py               # NEW: Apprise multi-channel notification action
│   ├── harness/
│   │   ├── engine.py                   # UPDATE: Enforce Search->Organize->Visualize state machine
│   │   ├── auto_visualizer.py          # NEW: Deterministic fallback ViewSpec synthesizer
│   │   └── web_organizer.py            # NEW: Structures web search results into DuckDB/docs
│   ├── security/                       # NEW: Production self-hosted auth & secrets
│   │   ├── auth.py                     # Local admin + OIDC / Forward-Auth header support
│   │   ├── rbac.py                     # Project roles: viewer, analyst, approver, admin
│   │   └── secrets.py                  # Fernet envelope encryption for connector creds
│   └── api/routes/
│       ├── health.py                   # NEW: /healthz and /readyz probes
│       ├── pipelines.py                # NEW: Sync schedules, pipeline runs, DLQ replay
│       └── watches.py                  # NEW: Recurring briefs & metric-linked DecisionCheckIn
```

---

## 3. Resilient Data Pipeline Architecture (Medallion Pattern)

### 3.1 Dual-Track Data Flow

| Stage | Structured Track (CSV, Parquet, JSON, SQL, APIs) | Unstructured Track (PDF, DOCX, HTML, RSS, Web) | Storage & Isolation |
| :--- | :--- | :--- | :--- |
| **1. Acquire** | `dlt_connector` (incremental cursor) or `local_dataset` upload | `web_url`, `rss_news`, `manual_clip`, or `web_organizer` (auto-search) | `vernier-worker` container |
| **2. Bronze (Raw)** | Immutable raw payload saved with SHA-256 `content_hash` | Raw HTML/PDF/JSON snapshot saved with SHA-256 `content_hash` | `data/blobs/<sha256>` |
| **3. Validate & Parse** | `quality.py` (Pandera checks: types, null spikes, schema drift). Bad rows -> `dlq_records` | `docling_parser` (optional `--profile docs`) or `trafilatura`/`pypdf` fallback -> Markdown + extracted tables | `vernier-worker` + `docling` |
| **4. Silver (Curated)** | Versioned immutable Parquet snapshot (`data/silver/<dataset_id>/<snapshot_id>.parquet`) | Structure-aware chunks indexed in FTS5 + `sqlite-vec` (or `pgvector`) | Atomic swap in metadata DB |
| **5. Gold (Serve)** | DuckDB read-only views over Silver Parquet + `semantic_entries` endorsed SQL views | Hybrid lexical + vector retrieval with provenance citations | `vernier-api` (Read-Only DuckDB) |

### 3.2 Core Pipeline Pydantic Models (`src/omni_bi/pipeline/models.py`)

Implement these exact models. Do not rename fields.

```python
from datetime import datetime
from enum import StrEnum
from typing import Any
from pydantic import BaseModel, Field


class PipelineStage(StrEnum):
    QUEUED = "queued"
    ACQUIRING = "acquiring"
    VALIDATING = "validating"
    INDEXING = "indexing"
    READY = "ready"
    DEGRADED = "degraded"  # Partial success; some rows sent to DLQ
    FAILED = "failed"


class SyncSchedule(BaseModel):
    schedule_id: str
    project_id: str
    source_id: str
    ingestor_name: str               # e.g. "dlt_connector", "rss_news", "web_url"
    cron_expr: str                   # Standard 5-field cron, e.g. "0 */6 * * *"
    config_encrypted: str            # Fernet-encrypted JSON connector params
    cursor_state_json: str = "{}"    # Incremental watermark persisted across runs
    enabled: bool = True
    last_run_at: datetime | None = None
    next_run_at: datetime | None = None


class QualityCheckResult(BaseModel):
    check_name: str
    passed: bool
    severity: str                    # "error" | "warning"
    affected_rows: int = 0
    details: str = ""


class PipelineRun(BaseModel):
    run_id: str
    project_id: str
    source_id: str
    idempotency_key: str             # f"{source_id}:{content_hash}:{schema_version}"
    stage: PipelineStage = PipelineStage.QUEUED
    bronze_hash: str | None = None
    silver_snapshot_path: str | None = None
    rows_ingested: int = 0
    rows_quarantined: int = 0
    quality_checks: list[QualityCheckResult] = Field(default_factory=list)
    error_message: str | None = None
    started_at: datetime
    completed_at: datetime | None = None


class DlqRecord(BaseModel):
    dlq_id: str
    pipeline_run_id: str
    source_id: str
    row_index: int | None = None
    raw_payload_json: str
    error_code: str                  # e.g. "SCHEMA_DRIFT", "TYPE_COERCION", "HTTP_429"
    error_detail: str
    replayed: bool = False
    created_at: datetime
```

### 3.3 `dlt` Ingestor Plugin Adapter (`src/omni_bi/plugins/ingestors/dlt_connector.py`)

Use `dlt` (`dlt[parquet]>=1.4`, alongside `pandera[pandas]>=0.22` and `pyarrow>=17`) to load structured sources into Staging Parquet without writing bespoke connector code. (We omit the `duckdb` extra on `dlt` because Medallion stages Parquet via `dlt.destinations.filesystem` and reads snapshots via Vernier's own DuckDB snapshot reader.)

```python
from pathlib import Path
from typing import Any
import dlt
from omni_bi.plugins.protocols import IngestorPlugin, IngestResult


class DltConnectorIngestor(IngestorPlugin):
    name = "dlt_connector"
    supported_sources = ("rest_api", "sql_database", "filesystem", "github", "stripe")

    def run_sync(
        self,
        *,
        source_type: str,
        source_config: dict[str, Any],
        dataset_name: str,
        staging_dir: Path,
        cursor_state: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Executes an incremental dlt pipeline writing Parquet files to staging_dir."""
        staging_dir.mkdir(parents=True, exist_ok=True)
        pipeline = dlt.pipeline(
            pipeline_name=f"vernier_{dataset_name}",
            destination=dlt.destinations.filesystem(bucket_url=str(staging_dir)),
            dataset_name=dataset_name,
        )
        resource = self._build_resource(source_type, source_config, cursor_state or {})
        load_info = pipeline.run(resource, loader_file_format="parquet")
        load_info.raise_on_failed_jobs()
        return {
            "load_id": load_info.loads_ids[-1] if load_info.loads_ids else None,
            "parquet_files": [str(p) for p in staging_dir.rglob("*.parquet")],
            "schema_hash": pipeline.default_schema.version_hash,
        }
```

### 3.4 Data Quality Gate & DLQ (`src/omni_bi/pipeline/quality.py`)

Before promoting a Bronze/Staging file to Silver Parquet:
1. Run deterministic checks: non-empty row count, column name normalization (`snake_case`), null-rate spike detection (>50% jump vs. prior snapshot emits `warning`), and schema drift detection (dropped or type-changed columns referenced by any `semantic_entries` query emit `error` or `warning`).
2. Split rows failing type coercion into `dlq_records` (up to 10,000 rows per run) instead of crashing the entire sync.
3. If `rows_quarantined > 0` and `rows_ingested > 0`, mark `PipelineRun.stage = PipelineStage.DEGRADED` and surface a yellow health badge in the UI.

### 3.5 Read-Only DuckDB Snapshot Reader (`src/omni_bi/store/duckdb_store.py`)

Modify `DuckDBStore` to eliminate writer locks:
- `vernier-worker` writes new snapshots to `data/silver/<dataset_id>/<snapshot_id>.parquet` and updates `datasets.active_snapshot_path` in `MetadataStore`.
- `vernier-api` creates an ephemeral in-memory DuckDB connection (`duckdb.connect(":memory:")`) per query with `memory_limit='1GB'`, `threads=2`, `SET allowed_paths = [<exact active Silver Parquet paths>]`, `SET enable_external_access=false`, extension loading disabled, and `SET lock_configuration=true` (DuckDB 2.0.1 forbids `read_only=True` on `:memory:` connections), registering allowed Silver Parquet views in `main` and `datasets.<name>` via `CREATE OR REPLACE VIEW ... AS SELECT * FROM read_parquet('<escaped_abs_path>')`.
- Keep `sql_guard.py` enforcing read-only `SELECT`/`WITH` statements, row caps (`LIMIT 1000`), and execution timeouts (`15s`).

---

## 4. Behavior-Driven Harness: Search-First, Organize & Mandatory Auto-Visualize

This section enforces the core product vision: **arbitrary data/URLs/RSS -> organize -> mandatory visualization**, and **if data is missing -> search web -> organize into structured data -> visualize**.

### 4.1 Deterministic Harness State Machine (`src/omni_bi/harness/engine.py`)

Implement this exact 5-step execution pipeline inside `HarnessEngine.run()`:

```text
[1. INTENT & COVERAGE PROBE]
   Inspect project datasets (DuckDB schemas) + documents (hybrid search).
   Compute `data_coverage`: "SUFFICIENT" | "PARTIAL" | "MISSING"
        │
        ├── If MISSING or PARTIAL (and web search enabled):
        │   [2. AUTO-ACQUIRE & ORGANIZE (`web_organizer.py`)]
        │   a) Run `web_search` (SearXNG / configured provider) for 3–5 authoritative URLs.
        │   b) Fetch & extract via `net/` (`egress.py` + `politeness.py` + `trafilatura`).
        │   c) Store raw blobs (Bronze) and index documents (Silver).
        │   d) If query is comparative or quantitative, run structured extraction pass
        │      to materialize a scoped Parquet table `web_extracted_<run_id>` in DuckDB.
        │   e) Emit SSE event `data_organized` with source count + extracted table schema.
        │
        ▼
[3. ANALYTICAL EXECUTION]
   Bounded tool loop (`max_steps=12`, `duckdb_sql`, `doc_search`, `lookup_semantic`).
   Collect `ExecutionProvenance` strictly from tool results.
        │
        ▼
[4. MANDATORY VISUALIZATION GATE (`auto_visualizer.py`)]
   Check if `run.emitted_view_specs` is non-empty.
   If EMPTY:
     Deterministically synthesize a `ViewSpec` from tool outputs:
     - Numeric time-series / grouped SQL rows -> `chart` (line/bar via ECharts)
     - Multi-entity attributes / 2+ rows -> `comparison_matrix` or `table`
     - Single aggregate / 1–4 scalar metrics -> `kpi_strip`
     - Qualitative / document-only synthesis -> `brief` (structured key points + citations)
   Emit SSE event `view_created` BEFORE `run_completed`.
        │
        ▼
[5. ACTION & LEARNING SIGNALS]
   If an external action is proposed -> emit `approval_required` (SHA-256 bound) and pause.
   Otherwise emit `run_completed` with linked `view_spec_ids` and `provenance_summary`.
```

### 4.2 Deterministic Fallback Visualizer Contract (`src/omni_bi/harness/auto_visualizer.py`)

Low-reasoning LLMs sometimes forget to call `create_view`. This pure-Python fallback guarantees 100% visual output:

```python
from omni_bi.view_models import ViewSpec


def ensure_mandatory_view(
    *,
    existing_views: list[ViewSpec],
    sql_results: list[dict],
    doc_snippets: list[dict],
    answer_markdown: str,
    query: str,
) -> list[ViewSpec]:
    """Guarantees every completed run returns at least one structured ViewSpec."""
    if existing_views:
        return existing_views

    if sql_results:
        last = sql_results[-1]
        cols: list[str] = last.get("columns", [])
        rows: list[list] = last.get("rows", [])
        if len(rows) == 1 and 1 <= len(cols) <= 4:
            return [ViewSpec.kpi_strip_from_row(title=query, columns=cols, row=rows[0])]
        if len(rows) >= 2 and _has_numeric_column(cols, rows):
            return [ViewSpec.chart_from_table(title=query, columns=cols, rows=rows)]
        return [ViewSpec.table_from_rows(title=query, columns=cols, rows=rows)]

    return [ViewSpec.brief_from_markdown(title=query, markdown=answer_markdown, sources=doc_snippets)]
```

---

## 5. Industry-Standard Action & Notification Plugins

Do not write bespoke integrations for Slack, Jira, Email, or CRM tools. Implement two generic plugins behind `ApprovalRequest`:

1. **`trigger_workflow` (`src/omni_bi/plugins/actions/trigger_workflow.py`)**:
   - Sends an HMAC-SHA256 signed JSON payload (`X-Vernier-Signature`) to a configured **n8n** or **Windmill** webhook URL.
   - Payload includes `project_id`, `decision_id`, `approval_id`, `summary`, `metrics`, and `provenance_urls`.
   - Allows self-hosters to connect Vernier insights to 400+ downstream apps visually in n8n/Windmill.
2. **`notify` (`src/omni_bi/plugins/actions/notify.py`)**:
   - Uses the **`apprise`** Python library (`apprise>=1.9`) to dispatch alerts to Slack, Teams, Discord, Telegram, Email, or PagerDuty using encrypted Apprise URLs stored in `security/secrets.py`.

---

## 6. Self-Hosted Production Packaging & Operations

### 6.1 Multi-Stage `Dockerfile` (Root)

```dockerfile
# Stage 1: Build React/Vite frontend
FROM node:22-alpine AS web-builder
WORKDIR /app/web
COPY web/package.json web/package-lock.json* ./
RUN npm ci
COPY web/ ./
RUN npm run build

# Stage 2: Slim Python 3.12 runtime with uv
FROM python:3.12-slim AS runtime
WORKDIR /app
RUN pip install --no-cache-dir uv
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev
COPY src/ ./src/
COPY alembic.ini ./
COPY alembic/ ./alembic/
COPY --from=web-builder /app/web/dist ./web/dist

ENV OMNI_BI_DATA_DIR=/data
VOLUME ["/data"]
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz')"
CMD ["uv", "run", "omni-bi", "serve", "--host", "0.0.0.0", "--port", "8000"]
```

### 6.2 Profile-Based `compose.yaml` (Root)

```yaml
services:
  vernier-api:
    build: .
    restart: unless-stopped
    ports: ["8000:8000"]
    env_file: .env
    volumes:
      - vernier_data:/data
    depends_on:
      - vernier-worker

  vernier-worker:
    build: .
    restart: unless-stopped
    command: ["uv", "run", "omni-bi", "worker"]
    env_file: .env
    volumes:
      - vernier_data:/data

  searxng:
    profiles: ["search"]
    image: searxng/searxng:latest
    restart: unless-stopped
    volumes:
      - ./web_search/settings.yml:/etc/searxng/settings.yml:ro

  docling:
    profiles: ["docs"]
    image: quay.io/docling-project/docling-serve:latest
    restart: unless-stopped
    environment:
      DOCLING_SERVE_ENABLE_UI: "false"

  n8n:
    profiles: ["actions"]
    image: n8nio/n8n:latest
    restart: unless-stopped
    ports: ["5678:5678"]
    volumes:
      - n8n_data:/home/node/.n8n

  postgres:
    profiles: ["team"]
    image: pgvector/pgvector:pg17
    restart: unless-stopped
    environment:
      POSTGRES_DB: vernier
      POSTGRES_USER: vernier
      POSTGRES_PASSWORD: ${POSTGRES_PASSWORD:-changeme}
    volumes:
      - pg_data:/var/lib/postgresql/data

volumes:
  vernier_data:
  n8n_data:
  pg_data:
```

### 6.3 Production Endpoints & CLI Commands

| Interface | Contract | Purpose |
| :--- | :--- | :--- |
| `GET /healthz` | Returns `200 {"status": "ok"}` | Container liveness probe |
| `GET /readyz` | Checks DB connectivity, worker heartbeat (<60s), and LLM endpoint; returns `200` or `503` | Load balancer / reverse proxy readiness |
| `omni-bi worker` | Starts durable job consumer loop with `SIGTERM` graceful drain | Isolated ingestion, transforms, watches |
| `omni-bi backup --out <dir>` | Atomically checkpoints SQLite (WAL), copies Silver Parquet + `data/blobs/` into tar.zst | Zero-downtime self-hosted backup |
| `omni-bi restore --in <file>` | Validates SHA-256 manifest and restores `/data` | Disaster recovery |
| `POST /v1/pipelines/{source_id}/sync` | Enqueues async sync job, returns `202 {"pipeline_run_id": "..."}` | Non-blocking ingestion trigger |
| `POST /v1/pipelines/dlq/{dlq_id}/replay` | Re-validates and replays quarantined record | Self-healing data pipeline |

---

## 7. Security, Auth & Observability Requirements

1. **Auth Modes (`OMNI_BI_AUTH_MODE`)**:
   - `local` (default for solo self-hosting): Single-admin session cookie backed by Argon2 password hash in `.env` or first-run setup screen.
   - `forward_auth`: Trusts reverse-proxy headers (`Remote-User`, `Remote-Email`, `Remote-Groups`) from **Authelia**, **Authentik**, or **Caddy**.
   - `oidc`: Standard OIDC login flow compatible with **Pocket ID** or **Keycloak**.
2. **Project RBAC**: Every mutating route enforces `viewer` (read/query), `analyst` (ingest/create views/propose actions), `approver` (approve/reject `ApprovalCard`), or `admin` (connectors/secrets/users).
3. **Secrets Encryption**: All connector API keys and webhook tokens MUST be encrypted using `cryptography.fernet.Fernet` with `OMNI_BI_MASTER_KEY` before writing to `MetadataStore`. Redact all secrets from logs via `src/omni_bi/redact.py`.
4. **OpenTelemetry**: Emit structured JSON logs and optional OTLP spans (`OMNI_BI_OTLP_ENDPOINT`) for `pipeline.run`, `harness.step`, `duckdb.query`, and `action.execute`, recording token counts and latency in `sqlite_telemetry.py`.

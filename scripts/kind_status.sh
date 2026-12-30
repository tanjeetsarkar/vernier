#!/usr/bin/env bash
# Read-only status and diagnostics snapshot for the local Vernier Kubernetes setup.
set -euo pipefail

CLUSTER_NAME="${CLUSTER_NAME:-vernier-local}"
NAMESPACE="${NAMESPACE:-vernier}"
RELEASE_NAME="${RELEASE_NAME:-vernier}"
BASE_URL="${BASE_URL:-http://127.0.0.1:8000}"
KUBECTL="${KUBECTL:-kubectl}"

SHOW_LOGS=0
SHOW_QUEUES=0
LOG_TAIL=40

usage() {
  cat <<'EOF'
Usage: bash scripts/kind_status.sh [options]

Displays a read-only status snapshot for the local Vernier kind + Helm stack.

Options:
  --logs          Print recent logs from core, worker, harness, and sandbox.
  --tail N        Number of log lines per service when using --logs (default: 40).
  --queues        Also inspect Redis Stream depths and Postgres schema_version/runs/batches.
  -h, --help      Show this help and exit.

Environment overrides:
  CLUSTER_NAME (vernier-local), NAMESPACE (vernier), RELEASE_NAME (vernier),
  BASE_URL (http://127.0.0.1:8000), KUBECTL.
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --logs)
      SHOW_LOGS=1
      shift
      ;;
    --tail)
      [[ $# -ge 2 && "$2" =~ ^[1-9][0-9]*$ ]] || { echo "ERROR: --tail requires a positive integer" >&2; exit 2; }
      LOG_TAIL="$2"
      shift 2
      ;;
    --queues)
      SHOW_QUEUES=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "ERROR: unknown option: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

if ! command -v "${KUBECTL}" >/dev/null 2>&1 && [[ -x "${HOME}/.local/bin/kubectl" ]]; then
  KUBECTL="${HOME}/.local/bin/kubectl"
fi

NODE_CONTAINER="${CLUSTER_NAME}-control-plane"

echo "==> kind cluster: ${CLUSTER_NAME}"
if ! kind get clusters 2>/dev/null | grep -qx "${CLUSTER_NAME}"; then
  echo "    NOT FOUND (create with: bash scripts/kind_up.sh)"
  exit 0
fi

running="$(docker inspect -f '{{.State.Running}}' "${NODE_CONTAINER}" 2>/dev/null || echo "unknown")"
echo "    Docker node container (${NODE_CONTAINER}) running: ${running}"
if [[ "${running}" != "true" ]]; then
  echo "    Cluster is stopped. Resume with: bash scripts/kind_up.sh --resume"
  exit 0
fi

echo
echo "==> Helm release (${RELEASE_NAME} in ${NAMESPACE})"
helm list -n "${NAMESPACE}" || true

echo
echo "==> Kubernetes workloads"
"${KUBECTL}" -n "${NAMESPACE}" get deploy,sts,pods,svc,pvc,jobs,ingress,networkpolicy || true

echo
echo "==> External readiness (${BASE_URL}/readyz)"
if curl -sf "${BASE_URL}/readyz"; then
  echo
else
  echo "    Not responding (app may be paused or still starting)"
fi

if [[ "${SHOW_QUEUES}" == "1" ]]; then
  echo
  echo "==> Redis Streams depths & DLQ"
  "${KUBECTL}" -n "${NAMESPACE}" exec -i vernier-redis-0 -- redis-cli --no-auth-warning <<'EOF' || true
XLEN vernier:jobs:harness:run
XLEN vernier:jobs:harness:batch
XLEN vernier:jobs:worker
XLEN vernier:learning:completed
XLEN vernier:jobs:dlq
EOF

  echo
  echo "==> Postgres schema & counts"
  "${KUBECTL}" -n "${NAMESPACE}" exec vernier-pg-0 -- psql -U vernier -d vernier -c \
    "SELECT key, value FROM meta WHERE key IN ('schema_version','worker_heartbeat');
     SELECT status, COUNT(*) FROM runs GROUP BY status;
     SELECT batch_id, job_type, status, completed_items, failed_items FROM batch_jobs ORDER BY created_at DESC LIMIT 5;" || true
fi

if [[ "${SHOW_LOGS}" == "1" ]]; then
  for app in vernier-core vernier-worker vernier-harness vernier-sandbox; do
    echo
    echo "==> Recent logs: ${app} (tail=${LOG_TAIL})"
    "${KUBECTL}" -n "${NAMESPACE}" logs -l "app=${app}" --tail="${LOG_TAIL}" --prefix=true || true
  done
fi

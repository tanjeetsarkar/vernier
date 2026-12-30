#!/usr/bin/env bash
# Start, build, deploy, or resume the local Vernier Kubernetes stack (kind + Helm).
#
# Usage:
#   bash scripts/kind_up.sh [options]
#
# Common workflows:
#   First run (build + create cluster + install):   bash scripts/kind_up.sh
#   Re-deploy after values/chart edits only:        bash scripts/kind_up.sh --skip-build --no-load
#   Resume after `kind_down.sh --pause/--stop`:     bash scripts/kind_up.sh --resume
#   Run with 2 Harness replicas + smoke test:       bash scripts/kind_up.sh --harness-replicas 2 --with-smoke
set -euo pipefail

CLUSTER_NAME="${CLUSTER_NAME:-vernier-local}"
NAMESPACE="${NAMESPACE:-vernier}"
RELEASE_NAME="${RELEASE_NAME:-vernier}"
CHART_DIR="${CHART_DIR:-charts/vernier}"
VALUES_FILE="${VALUES_FILE:-charts/vernier/values-local.yaml}"
KIND_CONFIG="${KIND_CONFIG:-deploy/kind/kind-config.yaml}"
BASE_URL="${BASE_URL:-http://127.0.0.1:8000}"
KUBECTL="${KUBECTL:-kubectl}"

SKIP_BUILD="${SKIP_BUILD:-0}"
NO_LOAD="${NO_LOAD:-0}"
SKIP_INGRESS="${SKIP_INGRESS:-0}"
PRELOAD_DOCLING="${PRELOAD_DOCLING:-0}"
RESUME_ONLY=0
WITH_SMOKE=0
DRY_RUN=0
HARNESS_REPLICAS=""
WAIT_TIMEOUT="${WAIT_TIMEOUT:-6m}"

usage() {
  cat <<'EOF'
Usage: bash scripts/kind_up.sh [options]

Starts or updates the local Vernier Kubernetes stack on kind using Helm.

Options:
  --resume                  Fast resume: start stopped kind node (if stopped) and scale
                            deployments/statefulsets back up without rebuilding or Helm upgrade.
  --skip-build              Skip `docker build` for core, harness, and sandbox images.
  --no-load                 Skip loading images into kind (implies --skip-build).
  --skip-ingress            Skip applying/waiting for ingress-nginx manifest.
  --preload-docling         Also stream the ~9.2 GB docling-serve image if cached locally.
  --harness-replicas N      Override `harness.replicas` (e.g., 2 for HA/chaos testing).
  --values FILE             Helm values file (default: charts/vernier/values-local.yaml).
  --timeout DURATION        Helm --wait timeout (default: 6m).
  --with-smoke              Run scripts/kind_smoke_test.sh (with SKIP_BUILD=1) after deploy.
  --dry-run                 Print commands without executing cluster changes.
  -h, --help                Show this help and exit.

Environment overrides:
  CLUSTER_NAME (vernier-local), NAMESPACE (vernier), RELEASE_NAME (vernier),
  CHART_DIR (charts/vernier), VALUES_FILE, KIND_CONFIG, BASE_URL (http://127.0.0.1:8000),
  KUBECTL, SKIP_BUILD (0|1), NO_LOAD (0|1), SKIP_INGRESS (0|1), PRELOAD_DOCLING (0|1),
  LLM_API_KEY (optional; leave unset to enter OpenRouter key in Settings -> Models & Providers).
EOF
}

die() {
  echo "ERROR: $*" >&2
  exit 1
}

run() {
  if [[ "${DRY_RUN}" == "1" ]]; then
    printf '[dry-run]'
    printf ' %q' "$@"
    printf '\n'
  else
    "$@"
  fi
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --resume)
      RESUME_ONLY=1
      shift
      ;;
    --skip-build)
      SKIP_BUILD=1
      shift
      ;;
    --no-load)
      NO_LOAD=1
      SKIP_BUILD=1
      shift
      ;;
    --skip-ingress)
      SKIP_INGRESS=1
      shift
      ;;
    --preload-docling)
      PRELOAD_DOCLING=1
      shift
      ;;
    --harness-replicas)
      [[ $# -ge 2 ]] || die "--harness-replicas requires a positive integer"
      [[ "$2" =~ ^[1-9][0-9]*$ ]] || die "--harness-replicas must be a positive integer, got '$2'"
      HARNESS_REPLICAS="$2"
      shift 2
      ;;
    --values)
      [[ $# -ge 2 ]] || die "--values requires a file path"
      VALUES_FILE="$2"
      shift 2
      ;;
    --timeout)
      [[ $# -ge 2 ]] || die "--timeout requires a duration (e.g. 6m)"
      WAIT_TIMEOUT="$2"
      shift 2
      ;;
    --with-smoke)
      WITH_SMOKE=1
      shift
      ;;
    --dry-run)
      DRY_RUN=1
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

echo "==> Checking prerequisites"
for tool in docker kind helm "${KUBECTL}"; do
  command -v "${tool}" >/dev/null 2>&1 || die "required tool not found in PATH: ${tool}"
done
if [[ "${DRY_RUN}" != "1" ]]; then
  docker version >/dev/null
  kind version
  helm version --short
  "${KUBECTL}" version --client
fi

NODE_CONTAINER="${CLUSTER_NAME}-control-plane"

ensure_cluster_running() {
  if ! kind get clusters 2>/dev/null | grep -qx "${CLUSTER_NAME}"; then
    [[ "${RESUME_ONLY}" == "1" ]] && die "kind cluster '${CLUSTER_NAME}' does not exist; run without --resume to create it"
    echo "==> Creating kind cluster '${CLUSTER_NAME}' (${KIND_CONFIG})"
    [[ -f "${KIND_CONFIG}" ]] || die "kind config not found: ${KIND_CONFIG}"
    run kind create cluster --name "${CLUSTER_NAME}" --config "${KIND_CONFIG}"
    return 0
  fi

  local state=""
  state="$(docker inspect -f '{{.State.Running}}' "${NODE_CONTAINER}" 2>/dev/null || true)"
  if [[ "${state}" == "false" ]]; then
    echo "==> Restarting stopped kind node container '${NODE_CONTAINER}'"
    run docker start "${NODE_CONTAINER}" >/dev/null
  else
    echo "==> Reusing running kind cluster '${CLUSTER_NAME}'"
  fi

  if [[ "${DRY_RUN}" != "1" ]]; then
    echo "==> Waiting for Kubernetes API server"
    local attempt=0
    until "${KUBECTL}" --context "kind-${CLUSTER_NAME}" get --raw=/readyz >/dev/null 2>&1; do
      attempt=$((attempt + 1))
      [[ "${attempt}" -le 60 ]] || die "Kubernetes API server did not become ready after 120s"
      sleep 2
    done
    "${KUBECTL}" config use-context "kind-${CLUSTER_NAME}" >/dev/null
  fi
}

scale_if_exists() {
  local kind_res="$1"
  local name="$2"
  local replicas="$3"
  if [[ "${DRY_RUN}" == "1" ]]; then
    echo "[dry-run] ${KUBECTL} -n ${NAMESPACE} scale ${kind_res}/${name} --replicas=${replicas}"
  elif "${KUBECTL}" -n "${NAMESPACE}" get "${kind_res}" "${name}" >/dev/null 2>&1; then
    "${KUBECTL}" -n "${NAMESPACE}" scale "${kind_res}" "${name}" --replicas="${replicas}"
  fi
}

wait_ready() {
  local label="$1"
  if [[ "${DRY_RUN}" == "1" ]]; then
    echo "[dry-run] ${KUBECTL} -n ${NAMESPACE} wait --for=condition=ready pod -l ${label} --timeout=${WAIT_TIMEOUT}"
  elif "${KUBECTL}" -n "${NAMESPACE}" get pods -l "${label}" --no-headers 2>/dev/null | grep -q .; then
    "${KUBECTL}" -n "${NAMESPACE}" wait --for=condition=ready pod -l "${label}" --timeout="${WAIT_TIMEOUT}"
  fi
}

print_endpoints() {
  echo
  echo "==> Vernier local Kubernetes is ready"
  echo "    UI & API:       ${BASE_URL}"
  echo "    Readiness:      ${BASE_URL}/readyz  (note: ingress-nginx intercepts /healthz)"
  echo "    Status check:   bash scripts/kind_status.sh"
  echo "    Pause (safe):   bash scripts/kind_down.sh"
  echo "    Stop cluster:   bash scripts/kind_down.sh --stop-cluster"
  echo "    MinIO console:  kubectl -n ${NAMESPACE} port-forward svc/vernier-minio 9001:9001"
}

ensure_cluster_running

if [[ "${RESUME_ONLY}" == "1" ]]; then
  echo "==> Resuming stateful services (if scaled to 0)"
  for sts in vernier-pg vernier-redis vernier-minio; do
    scale_if_exists statefulset "${sts}" 1
  done
  for lbl in "app=vernier-pg" "app=vernier-redis" "app=vernier-minio"; do
    wait_ready "${lbl}"
  done

  echo "==> Resuming app deployments"
  scale_if_exists deployment vernier-core 1
  scale_if_exists deployment vernier-worker 1
  scale_if_exists deployment vernier-harness "${HARNESS_REPLICAS:-1}"
  scale_if_exists deployment vernier-sandbox 1
  scale_if_exists deployment searxng 1
  scale_if_exists deployment docling 1

  for deploy in vernier-core vernier-worker vernier-harness vernier-sandbox; do
    if [[ "${DRY_RUN}" == "1" ]]; then
      echo "[dry-run] ${KUBECTL} -n ${NAMESPACE} rollout status deployment/${deploy} --timeout=${WAIT_TIMEOUT}"
    elif "${KUBECTL}" -n "${NAMESPACE}" get deployment "${deploy}" >/dev/null 2>&1; then
      "${KUBECTL}" -n "${NAMESPACE}" rollout status "deployment/${deploy}" --timeout="${WAIT_TIMEOUT}"
    fi
  done

  if [[ "${DRY_RUN}" != "1" ]]; then
    curl -sf "${BASE_URL}/readyz" && echo || echo "WARN: ${BASE_URL}/readyz not responding yet (check bash scripts/kind_status.sh)"
  fi
  print_endpoints
  exit 0
fi

[[ -f "${VALUES_FILE}" ]] || die "Helm values file not found: ${VALUES_FILE} (pass --values FILE or create charts/vernier/values-local.yaml)"

if [[ "${SKIP_INGRESS}" != "1" ]]; then
  echo "==> Installing/verifying ingress-nginx"
  run "${KUBECTL}" apply -f https://raw.githubusercontent.com/kubernetes/ingress-nginx/main/deploy/static/provider/kind/deploy.yaml
  run "${KUBECTL}" wait --namespace ingress-nginx \
    --for=condition=ready pod \
    --selector=app.kubernetes.io/component=controller \
    --timeout=180s
fi

if [[ "${SKIP_BUILD}" != "1" ]]; then
  echo "==> Building Docker images (vernier/core:dev, vernier/harness:dev, vernier/sandbox:dev)"
  run docker build -f Dockerfile         -t vernier/core:dev .
  run docker build -f Dockerfile.harness -t vernier/harness:dev .
  run docker build -f Dockerfile.sandbox -t vernier/sandbox:dev .
fi

if [[ "${NO_LOAD}" != "1" ]]; then
  echo "==> Loading Vernier images into kind (${CLUSTER_NAME})"
  run kind load docker-image vernier/core:dev vernier/harness:dev vernier/sandbox:dev --name "${CLUSTER_NAME}"

  # Stream small upstream images cached in host Docker directly into kind containerd
  # to avoid tmpfs /tmp quota failures. Skip ~9.2 GB docling-serve unless requested.
  UPSTREAM_IMAGES=(
    "pgvector/pgvector:pg17"
    "redis:7.4-alpine"
    "cgr.dev/chainguard/minio:latest"
    "searxng/searxng:latest"
  )
  if [[ "${PRELOAD_DOCLING}" == "1" ]]; then
    UPSTREAM_IMAGES+=("quay.io/docling-project/docling-serve:latest")
  fi
  for img in "${UPSTREAM_IMAGES[@]}"; do
    if docker image inspect "${img}" >/dev/null 2>&1; then
      echo "==> Streaming cached upstream image into ${NODE_CONTAINER}: ${img}"
      if [[ "${DRY_RUN}" == "1" ]]; then
        echo "[dry-run] docker save ${img} | docker exec -i ${NODE_CONTAINER} ctr --namespace=k8s.io images import -"
      else
        docker save "${img}" | docker exec -i "${NODE_CONTAINER}" ctr --namespace=k8s.io images import - >/dev/null
      fi
    fi
  done
fi

echo "==> Ensuring namespace '${NAMESPACE}' and split least-privilege secrets"
if [[ "${DRY_RUN}" == "1" ]]; then
  echo "[dry-run] ${KUBECTL} create namespace ${NAMESPACE} --dry-run=client -o yaml | ${KUBECTL} apply -f -"
  echo "[dry-run] create vernier-core-secrets & vernier-harness-secrets if absent"
else
  "${KUBECTL}" create namespace "${NAMESPACE}" --dry-run=client -o yaml | "${KUBECTL}" apply -f -
  if ! "${KUBECTL}" -n "${NAMESPACE}" get secret vernier-core-secrets >/dev/null 2>&1; then
    MASTER_KEY="$(python3 -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())')"
    INTERNAL_JWT_KEY="$(openssl rand -hex 32)"
    INTERNAL_SVC_TOKEN="$(openssl rand -hex 32)"
    DB_URL="postgresql+asyncpg://vernier:changeme@vernier-pg:5432/vernier"
    REDIS_URL="redis://vernier-redis:6379/0"

    "${KUBECTL}" -n "${NAMESPACE}" create secret generic vernier-core-secrets \
      --from-literal=OMNI_BI_MASTER_KEY="${MASTER_KEY}" \
      --from-literal=INTERNAL_JWT_SECRET="${INTERNAL_JWT_KEY}" \
      --from-literal=INTERNAL_SERVICE_TOKEN="${INTERNAL_SVC_TOKEN}" \
      --from-literal=OMNI_DATABASE_URL="${DB_URL}" \
      --from-literal=REDIS_URL="${REDIS_URL}" \
      --from-literal=S3_ACCESS_KEY="minioadmin" \
      --from-literal=S3_SECRET_KEY="minioadmin" \
      --from-literal=LLM_API_KEY="${LLM_API_KEY:-}" \
      --from-literal=OMNI_API_KEY="${OMNI_API_KEY:-}"

    "${KUBECTL}" -n "${NAMESPACE}" create secret generic vernier-harness-secrets \
      --from-literal=OMNI_DATABASE_URL="${DB_URL}" \
      --from-literal=REDIS_URL="${REDIS_URL}" \
      --from-literal=INTERNAL_SERVICE_TOKEN="${INTERNAL_SVC_TOKEN}" \
      --from-literal=LLM_API_KEY=""
  fi
fi

HELM_ARGS=(
  upgrade --install "${RELEASE_NAME}" "${CHART_DIR}"
  --namespace "${NAMESPACE}"
  -f "${VALUES_FILE}"
  --wait --timeout "${WAIT_TIMEOUT}"
)
if [[ -n "${HARNESS_REPLICAS}" ]]; then
  HELM_ARGS+=(--set "harness.replicas=${HARNESS_REPLICAS}")
fi

echo "==> Deploying Helm release '${RELEASE_NAME}' using ${VALUES_FILE}"
run helm "${HELM_ARGS[@]}"

if [[ "${DRY_RUN}" != "1" ]]; then
  echo "==> Cluster resources"
  "${KUBECTL}" -n "${NAMESPACE}" get pods,svc,ingress
  echo "==> Checking ${BASE_URL}/readyz"
  curl -sf "${BASE_URL}/readyz" && echo || echo "WARN: ${BASE_URL}/readyz did not return 200 yet"
fi

if [[ "${WITH_SMOKE}" == "1" ]]; then
  echo "==> Running scripts/kind_smoke_test.sh (SKIP_BUILD=1)"
  if [[ "${DRY_RUN}" == "1" ]]; then
    echo "[dry-run] SKIP_BUILD=1 bash scripts/kind_smoke_test.sh"
  else
    SKIP_BUILD=1 bash scripts/kind_smoke_test.sh
  fi
fi

print_endpoints

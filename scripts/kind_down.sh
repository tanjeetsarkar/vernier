#!/usr/bin/env bash
# Safely pause, stop, uninstall, or delete the local Vernier Kubernetes setup (kind + Helm).
#
# Default action is `--pause` (scales app deployments to 0; keeps ALL data, secrets, and cluster).
# Destructive actions (`--wipe-data`, `--delete-cluster`) require confirmation or `--yes`.
set -euo pipefail

CLUSTER_NAME="${CLUSTER_NAME:-vernier-local}"
NAMESPACE="${NAMESPACE:-vernier}"
RELEASE_NAME="${RELEASE_NAME:-vernier}"
KUBECTL="${KUBECTL:-kubectl}"

MODE="pause"
INCLUDE_STATEFUL=0
ASSUME_YES=0
DRY_RUN=0

usage() {
  cat <<'EOF'
Usage: bash scripts/kind_down.sh [mode] [options]

Stops or tears down the local Vernier Kubernetes setup cleanly.

Modes (pick one; default is --pause):
  --pause              Scale app deployments to 0 replicas. Keeps Postgres, Redis, MinIO,
                       PVCs, secrets, and the kind cluster intact (fast resume via kind_up.sh --resume).
  --stop-cluster       Stop the kind Docker node container (`docker stop`). Frees all CPU/RAM
                       while preserving cluster state, images, secrets, and PVCs on disk.
  --uninstall          Run `helm uninstall` for the release. Keeps namespace, PVCs, secrets,
                       and the kind cluster intact.
  --wipe-data          DESTRUCTIVE: Uninstall Helm release AND delete all PVCs in namespace.
                       Requires confirmation (or --yes).
  --delete-cluster     DESTRUCTIVE: Delete the entire kind cluster (`kind delete cluster`).
                       Requires confirmation (or --yes).

Options:
  --include-stateful   With --pause, also scale StatefulSets (vernier-pg, vernier-redis,
                       vernier-minio) to 0 (data stays safely in PVCs).
  -y, --yes            Skip interactive confirmation for destructive modes.
  --dry-run            Print commands without making any changes.
  -h, --help           Show this help and exit.

Environment overrides:
  CLUSTER_NAME (vernier-local), NAMESPACE (vernier), RELEASE_NAME (vernier), KUBECTL.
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

confirm_destructive() {
  local prompt="$1"
  if [[ "${ASSUME_YES}" == "1" || "${DRY_RUN}" == "1" ]]; then
    return 0
  fi
  if [[ ! -t 0 ]]; then
    die "${prompt} — re-run with --yes in non-interactive shells"
  fi
  local reply=""
  read -r -p "${prompt} [y/N]: " reply
  case "${reply}" in
    y|Y|yes|YES)
      return 0
      ;;
    *)
      echo "Aborted."
      exit 0
      ;;
  esac
}

mode_set=0
set_mode() {
  if [[ "${mode_set}" == "1" && "${MODE}" != "$1" ]]; then
    die "choose only one mode (already set --${MODE}, cannot also set --$1)"
  fi
  MODE="$1"
  mode_set=1
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --pause)
      set_mode "pause"
      shift
      ;;
    --stop-cluster)
      set_mode "stop-cluster"
      shift
      ;;
    --uninstall)
      set_mode "uninstall"
      shift
      ;;
    --wipe-data)
      set_mode "wipe-data"
      shift
      ;;
    --delete-cluster)
      set_mode "delete-cluster"
      shift
      ;;
    --include-stateful)
      INCLUDE_STATEFUL=1
      shift
      ;;
    -y|--yes)
      ASSUME_YES=1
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

scale_zero_if_exists() {
  local kind_res="$1"
  local name="$2"
  if [[ "${DRY_RUN}" == "1" ]]; then
    echo "[dry-run] ${KUBECTL} -n ${NAMESPACE} scale ${kind_res}/${name} --replicas=0"
  elif "${KUBECTL}" -n "${NAMESPACE}" get "${kind_res}" "${name}" >/dev/null 2>&1; then
    "${KUBECTL}" -n "${NAMESPACE}" scale "${kind_res}" "${name}" --replicas=0
  fi
}

NODE_CONTAINER="${CLUSTER_NAME}-control-plane"

case "${MODE}" in
  pause)
    command -v "${KUBECTL}" >/dev/null 2>&1 || die "required tool not found in PATH: ${KUBECTL}"
    echo "==> Pausing Vernier app deployments in namespace '${NAMESPACE}'"
    for deploy in vernier-core vernier-worker vernier-harness vernier-sandbox searxng docling; do
      scale_zero_if_exists deployment "${deploy}"
    done
    if [[ "${INCLUDE_STATEFUL}" == "1" ]]; then
      echo "==> Pausing stateful services (PVCs preserved)"
      for sts in vernier-pg vernier-redis vernier-minio; do
        scale_zero_if_exists statefulset "${sts}"
      done
    fi
    echo "==> Done. All data, PVCs, secrets, and cluster '${CLUSTER_NAME}' are preserved."
    echo "    Resume later with: bash scripts/kind_up.sh --resume"
    ;;

  stop-cluster)
    command -v docker >/dev/null 2>&1 || die "required tool not found in PATH: docker"
    echo "==> Stopping kind node container '${NODE_CONTAINER}'"
    if [[ "${DRY_RUN}" == "1" ]]; then
      run docker stop "${NODE_CONTAINER}"
    elif docker inspect "${NODE_CONTAINER}" >/dev/null 2>&1; then
      run docker stop "${NODE_CONTAINER}" >/dev/null
    else
      echo "    Container '${NODE_CONTAINER}' not found (already deleted?)."
    fi
    echo "==> Done. Disk state (images, secrets, PVCs) is preserved."
    echo "    Start again with: bash scripts/kind_up.sh --resume"
    ;;

  uninstall)
    command -v helm >/dev/null 2>&1 || die "required tool not found in PATH: helm"
    echo "==> Uninstalling Helm release '${RELEASE_NAME}' from namespace '${NAMESPACE}' (PVCs & secrets kept)"
    if [[ "${DRY_RUN}" == "1" ]]; then
      run helm uninstall "${RELEASE_NAME}" --namespace "${NAMESPACE}"
    elif helm status "${RELEASE_NAME}" --namespace "${NAMESPACE}" >/dev/null 2>&1; then
      run helm uninstall "${RELEASE_NAME}" --namespace "${NAMESPACE}"
    else
      echo "    Release '${RELEASE_NAME}' is not installed in namespace '${NAMESPACE}'."
    fi
    echo "==> Done. Reinstall anytime with: bash scripts/kind_up.sh --skip-build"
    ;;

  wipe-data)
    command -v helm >/dev/null 2>&1 || die "required tool not found in PATH: helm"
    command -v "${KUBECTL}" >/dev/null 2>&1 || die "required tool not found in PATH: ${KUBECTL}"
    confirm_destructive "DESTRUCTIVE: Uninstall '${RELEASE_NAME}' and DELETE ALL PVCs in namespace '${NAMESPACE}'?"
    if [[ "${DRY_RUN}" == "1" ]]; then
      run helm uninstall "${RELEASE_NAME}" --namespace "${NAMESPACE}"
      run "${KUBECTL}" -n "${NAMESPACE}" delete pvc --all
    else
      if helm status "${RELEASE_NAME}" --namespace "${NAMESPACE}" >/dev/null 2>&1; then
        run helm uninstall "${RELEASE_NAME}" --namespace "${NAMESPACE}"
      fi
      run "${KUBECTL}" -n "${NAMESPACE}" delete pvc --all --ignore-not-found
    fi
    echo "==> Done. PVCs wiped in namespace '${NAMESPACE}' (secrets and cluster kept)."
    ;;

  delete-cluster)
    command -v kind >/dev/null 2>&1 || die "required tool not found in PATH: kind"
    confirm_destructive "DESTRUCTIVE: Permanently DELETE kind cluster '${CLUSTER_NAME}' and all local data?"
    run kind delete cluster --name "${CLUSTER_NAME}"
    echo "==> Done. Recreate anytime with: bash scripts/kind_up.sh"
    ;;
esac

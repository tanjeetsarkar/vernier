#!/usr/bin/env bash
# Build images, bootstrap local kind cluster + ingress-nginx, install Helm chart,
# run helm test, verify vernier-sandbox secret/egress isolation, and test plugin hot-reload.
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

if ! command -v "${KUBECTL}" >/dev/null 2>&1 && [[ -x "${HOME}/.local/bin/kubectl" ]]; then
  KUBECTL="${HOME}/.local/bin/kubectl"
fi

echo "==> Checking prerequisites"
docker version >/dev/null
kind version
helm version
"${KUBECTL}" version --client

if [[ "${SKIP_BUILD}" != "1" ]]; then
  echo "==> Building Docker images (core, harness, sandbox)"
  docker build -f Dockerfile         -t vernier/core:dev .
  docker build -f Dockerfile.harness -t vernier/harness:dev .
  docker build -f Dockerfile.sandbox -t vernier/sandbox:dev .
fi

if ! kind get clusters | grep -qx "${CLUSTER_NAME}"; then
  echo "==> Creating kind cluster ${CLUSTER_NAME}"
  kind create cluster --name "${CLUSTER_NAME}" --config "${KIND_CONFIG}"
else
  echo "==> Reusing existing kind cluster ${CLUSTER_NAME}"
fi

echo "==> Installing/verifying ingress-nginx"
"${KUBECTL}" apply -f https://raw.githubusercontent.com/kubernetes/ingress-nginx/main/deploy/static/provider/kind/deploy.yaml
"${KUBECTL}" wait --namespace ingress-nginx \
  --for=condition=ready pod \
  --selector=app.kubernetes.io/component=controller \
  --timeout=180s

echo "==> Loading Vernier images into kind (${CLUSTER_NAME})"
kind load docker-image vernier/core:dev vernier/harness:dev vernier/sandbox:dev --name "${CLUSTER_NAME}"

# Preload small upstream images already cached in host Docker via direct stdin pipe
# (avoids tmpfs /tmp quota failures). Skip the ~9.2 GB docling-serve image unless
# PRELOAD_DOCLING=1 is set so small root filesystems are not filled.
UPSTREAM_IMAGES=(
  "pgvector/pgvector:pg17"
  "redis:7.4-alpine"
  "cgr.dev/chainguard/minio:latest"
  "searxng/searxng:latest"
)
if [[ "${PRELOAD_DOCLING:-0}" == "1" ]]; then
  UPSTREAM_IMAGES+=("quay.io/docling-project/docling-serve:latest")
fi
NODE_CONTAINER="${CLUSTER_NAME}-control-plane"
for img in "${UPSTREAM_IMAGES[@]}"; do
  if docker image inspect "${img}" >/dev/null 2>&1; then
    echo "==> Streaming cached image into kind (${NODE_CONTAINER}): ${img}"
    docker save "${img}" | docker exec -i "${NODE_CONTAINER}" ctr --namespace=k8s.io images import - >/dev/null
  fi
done

echo "==> Ensuring namespace ${NAMESPACE} and split least-privilege secrets"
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
    --from-literal=LLM_API_KEY="${LLM_API_KEY:-ollama}" \
    --from-literal=OMNI_API_KEY=""

  "${KUBECTL}" -n "${NAMESPACE}" create secret generic vernier-harness-secrets \
    --from-literal=OMNI_DATABASE_URL="${DB_URL}" \
    --from-literal=REDIS_URL="${REDIS_URL}" \
    --from-literal=INTERNAL_SERVICE_TOKEN="${INTERNAL_SVC_TOKEN}"
fi

echo "==> Deploying Helm chart (${RELEASE_NAME})"
helm upgrade --install "${RELEASE_NAME}" "${CHART_DIR}" \
  --namespace "${NAMESPACE}" \
  -f "${VALUES_FILE}" \
  --wait --timeout 6m

echo "==> Running helm test"
helm test "${RELEASE_NAME}" --namespace "${NAMESPACE}" --logs

echo "==> Verifying pod readiness"
"${KUBECTL}" -n "${NAMESPACE}" get pods,svc,ingress,networkpolicy

echo "==> Verifying vernier-harness holds zero Core/LLM secrets in core gateway mode"
"${KUBECTL}" -n "${NAMESPACE}" exec -i deploy/vernier-harness -- python - <<'PY'
import os, sys

mode = os.environ.get("LLM_GATEWAY_MODE", "core")
forbidden = ["OMNI_BI_MASTER_KEY", "INTERNAL_JWT_SECRET", "S3_ACCESS_KEY", "S3_SECRET_KEY"]
if mode == "core":
    forbidden.append("LLM_API_KEY")
leaked = [k for k in forbidden if os.environ.get(k)]
if leaked:
    sys.exit(f"FAIL harness leaked env vars in mode={mode}: {leaked}")
print(f"PASS harness env contains zero forbidden secrets (LLM_GATEWAY_MODE={mode})")
PY

echo "==> Verifying vernier-sandbox holds zero secrets and blocks outbound egress"
"${KUBECTL}" -n "${NAMESPACE}" exec -i deploy/vernier-sandbox -- python - <<'PY'
import os, socket, sys

forbidden = ("OMNI_BI_MASTER_KEY", "INTERNAL_JWT_SECRET", "INTERNAL_SERVICE_TOKEN", "OMNI_DATABASE_URL", "REDIS_URL", "S3_ACCESS_KEY", "S3_SECRET_KEY", "LLM_API_KEY")
leaked = [k for k in forbidden if os.environ.get(k)]
if leaked:
    sys.exit(f"FAIL sandbox leaked env vars: {leaked}")
print("PASS sandbox env contains zero Core/Harness secrets")

# Note: kind's default kindnet CNI may not enforce NetworkPolicy unless Calico/Cilium is installed.
try:
    sock = socket.create_connection(("169.254.169.254", 80), timeout=2)
    sock.close()
    print("WARN sandbox reached 169.254.169.254:80 (check CNI NetworkPolicy enforcement)")
except OSError:
    print("PASS sandbox egress to 169.254.169.254:80 blocked")
PY

echo "==> Verifying Ingress readyz at ${BASE_URL} (note: ingress-nginx intercepts /healthz with empty 200)"
curl -sf "${BASE_URL}/readyz" && echo

echo "==> Verifying runtime Tier-A plugin install + hot-reload (zero restarts)"
python3 - <<PY
import io, json, time, urllib.request, zipfile

buf = io.BytesIO()
with zipfile.ZipFile(buf, "w") as zf:
    zf.writestr(
        "smoke-skill/SKILL.md",
        "---\nname: smoke-skill\ndescription: Smoke test skill.\nallowed-tools: [list_sources]\n---\n\n# Smoke\n",
    )
data = buf.getvalue()
boundary = "----VernierSmokeBoundary"
body = (
    f"--{boundary}\r\n"
    'Content-Disposition: form-data; name="file"; filename="smoke-skill.zip"\r\n'
    "Content-Type: application/zip\r\n\r\n"
).encode() + data + (
    f"\r\n--{boundary}\r\n"
    'Content-Disposition: form-data; name="scope"\r\n\r\nproject\r\n'
    f"--{boundary}--\r\n"
).encode()

req = urllib.request.Request(
    "${BASE_URL}/v1/plugins/install",
    data=body,
    headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    method="POST",
)
with urllib.request.urlopen(req, timeout=20) as resp:
    installed = json.loads(resp.read())
plugin_id = installed["plugin"]["plugin_id"]
print(f"PASS installed {plugin_id} status={installed['plugin']['status']}")

approve = urllib.request.Request("${BASE_URL}/v1/plugins/" + plugin_id + "/approve", method="POST")
with urllib.request.urlopen(approve, timeout=20) as resp:
    approved = json.loads(resp.read())
assert approved["status"] == "active", approved
print(f"PASS approved {plugin_id} -> active")
PY

sleep 2
"${KUBECTL}" -n "${NAMESPACE}" logs -l app=vernier-harness --tail=50 | grep "plugin.reloaded" || \
  echo "WARN plugin.reloaded log not seen yet (check Harness logs)"

echo "==> Verifying v2.1 runtime settings hot-reload & model allowlist (supports auth or unauth mode)"
SMOKE_API_KEY="${OMNI_API_KEY:-}" SMOKE_ADMIN_EMAIL="${SMOKE_ADMIN_EMAIL:-}" SMOKE_ADMIN_PASSWORD="${SMOKE_ADMIN_PASSWORD:-}" BASE_URL="${BASE_URL}" python3 - <<'PY'
import http.cookiejar, json, os, urllib.error, urllib.request

base = os.environ["BASE_URL"].rstrip("/")
jar = http.cookiejar.CookieJar()
opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
extra_headers = {}
if os.environ.get("SMOKE_API_KEY"):
    extra_headers["X-API-Key"] = os.environ["SMOKE_API_KEY"]

email = os.environ.get("SMOKE_ADMIN_EMAIL", "").strip()
password = os.environ.get("SMOKE_ADMIN_PASSWORD", "")
if email and password:
    req = urllib.request.Request(
        f"{base}/v1/auth/login",
        data=json.dumps({"username": email, "password": password}).encode(),
        headers={"Content-Type": "application/json", **extra_headers},
        method="POST",
    )
    with opener.open(req, timeout=15) as resp:
        assert resp.status == 200, f"login failed: {resp.status}"
    print("PASS authenticated smoke session")

def api_req(method, path, payload=None):
    hdrs = dict(extra_headers)
    data = None
    if payload is not None:
        data = json.dumps(payload).encode()
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(f"{base}{path}", data=data, headers=hdrs, method=method)
    return opener.open(req, timeout=15)

with api_req("GET", "/v1/admin/settings/limits") as resp:
    orig = json.loads(resp.read())

updated = dict(orig)
updated["max_steps"] = 9 if orig.get("max_steps") != 9 else 10
with api_req("PUT", "/v1/admin/settings/limits", updated) as resp:
    saved = json.loads(resp.read())
assert saved["max_steps"] == updated["max_steps"], saved

# Restore original limits immediately
api_req("PUT", "/v1/admin/settings/limits", orig).close()
print("PASS updated and restored /v1/admin/settings/limits")

with api_req("GET", "/v1/models/available") as resp:
    models = json.loads(resp.read())
assert isinstance(models, list) and len(models) >= 1, models
print(f"PASS /v1/models/available returned {len(models)} model(s)")

with api_req("POST", "/v1/threads", {"title": "smoke-model-check"}) as resp:
    thread_id = json.loads(resp.read())["id"]

try:
    api_req("POST", f"/v1/threads/{thread_id}/runs", {"prompt": "test", "model_id": "disallowed/model"}).close()
    raise SystemExit("FAIL expected 403 for disallowed model_id")
except urllib.error.HTTPError as exc:
    assert exc.code == 403, f"expected 403, got {exc.code}"
    print("PASS disallowed model_id rejected with HTTP 403")

with api_req("GET", "/v1/projects/prj_default/report/blueprint") as resp:
    bp = json.loads(resp.read())
assert isinstance(bp.get("slots"), list) and len(bp["slots"]) >= 1, bp
print(f"PASS /v1/projects/prj_default/report/blueprint returned {len(bp['slots'])} slot(s)")
PY

sleep 2
"${KUBECTL}" -n "${NAMESPACE}" logs -l app=vernier-harness --tail=50 | grep "settings.reloaded" || \
  echo "WARN settings.reloaded log not seen yet (check Harness logs)"

echo "==> Verifying Phase 4 PDF/DOCX/SVG export stack inside vernier-core (readOnlyRootFilesystem)"
"${KUBECTL}" -n "${NAMESPACE}" exec -i deploy/vernier-core -- python - <<'PY'
import cairosvg, docx, weasyprint
from omni_bi.reports.chart_svg import render_rich_viz_svg, svg_to_png_bytes
from omni_bi.reports.exporters import render_html_to_pdf_bytes
from vernier_contracts.reports_v2 import RichVizSpec

spec = RichVizSpec(
    viz_id="rv_smoke",
    viz_type="bar",
    title="Smoke",
    data=[{"category": "A", "value": 10}, {"category": "B", "value": 25}],
    source_ids=[],
)
svg = render_rich_viz_svg(spec)
png = svg_to_png_bytes(svg)
pdf = render_html_to_pdf_bytes(f"<html><body>{svg}</body></html>")
assert png.startswith(b"\x89PNG"), "invalid PNG"
assert pdf.startswith(b"%PDF-"), "invalid PDF"
print(f"PASS Phase 4 export stack ready (png={len(png)}B, pdf={len(pdf)}B)")
PY

echo "==> kind smoke test complete"

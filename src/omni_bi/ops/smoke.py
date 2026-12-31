"""Shared Python smoke-test suite for both Docker Compose and Kubernetes deployments."""

from __future__ import annotations

import http.cookiejar
import io
import json
import time
import urllib.error
import urllib.request
import zipfile
from typing import Any, Literal

import typer

from omni_bi.ops.runner import ShellRunner, safe_exec_echo

TargetKind = Literal["compose", "k8s"]

_HARNESS_SECRET_PROBE = """import os, sys
mode = os.environ.get("LLM_GATEWAY_MODE", "core")
forbidden = ["OMNI_BI_MASTER_KEY", "INTERNAL_JWT_SECRET", "S3_ACCESS_KEY", "S3_SECRET_KEY"]
if mode == "core":
    forbidden.append("LLM_API_KEY")
leaked = [k for k in forbidden if os.environ.get(k)]
if leaked:
    sys.exit(f"FAIL harness leaked env vars in mode={mode}: {leaked}")
print(f"PASS harness env contains zero forbidden secrets (LLM_GATEWAY_MODE={mode})")
"""

_SANDBOX_ISOLATION_PROBE = """import os, socket, sys
forbidden = (
    "OMNI_BI_MASTER_KEY", "INTERNAL_JWT_SECRET", "INTERNAL_SERVICE_TOKEN",
    "OMNI_DATABASE_URL", "REDIS_URL", "S3_ACCESS_KEY", "S3_SECRET_KEY", "LLM_API_KEY",
)
leaked = [k for k in forbidden if os.environ.get(k)]
if leaked:
    sys.exit(f"FAIL sandbox leaked env vars: {leaked}")
print("PASS sandbox env contains zero Core/Harness secrets")
try:
    sock = socket.create_connection(("169.254.169.254", 80), timeout=2)
    sock.close()
    print("WARN sandbox reached 169.254.169.254:80 (check CNI NetworkPolicy enforcement)")
except OSError:
    print("PASS sandbox egress to 169.254.169.254:80 blocked")
"""

_EXPORT_STACK_PROBE = """import cairosvg, docx, weasyprint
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
assert png.startswith(b"\\x89PNG"), "invalid PNG"
assert pdf.startswith(b"%PDF-"), "invalid PDF"
print(f"PASS Phase 4 export stack ready (png={len(png)}B, pdf={len(pdf)}B)")
"""


def _build_smoke_skill_zip() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "smoke-skill/SKILL.md",
            "---\nname: smoke-skill\ndescription: Smoke test skill.\n"
            "allowed-tools: [list_sources]\n---\n\n# Smoke\n",
        )
    return buf.getvalue()


def _exec_argv(
    target: TargetKind,
    service: str,
    *,
    namespace: str,
    kubectl: str,
    compose_file: str,
) -> list[str]:
    if target == "k8s":
        return [kubectl, "-n", namespace, "exec", "-i", f"deploy/{service}", "--", "python", "-"]
    svc = "vernier-api" if service == "vernier-core" else service
    return ["docker", "compose", "-f", compose_file, "exec", "-T", svc, "python", "-"]


def _logs_argv(
    target: TargetKind,
    service: str,
    *,
    namespace: str,
    kubectl: str,
    compose_file: str,
    tail: int = 60,
) -> list[str]:
    if target == "k8s":
        return [kubectl, "-n", namespace, "logs", "-l", f"app={service}", f"--tail={tail}"]
    svc = "vernier-api" if service == "vernier-core" else service
    return ["docker", "compose", "-f", compose_file, "logs", f"--tail={tail}", svc]


def _make_api_opener(
    base_url: str,
    *,
    api_key: str | None = None,
    admin_email: str | None = None,
    admin_password: str | None = None,
) -> tuple[urllib.request.OpenerDirector, dict[str, str]]:
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    headers: dict[str, str] = {}
    if api_key:
        headers["X-API-Key"] = api_key
    if admin_email and admin_password:
        req = urllib.request.Request(
            f"{base_url.rstrip('/')}/v1/auth/login",
            data=json.dumps({"username": admin_email.strip(), "password": admin_password}).encode(),
            headers={"Content-Type": "application/json", **headers},
            method="POST",
        )
        with opener.open(req, timeout=15) as resp:
            if resp.status != 200:
                raise RuntimeError(f"smoke login failed: HTTP {resp.status}")
        typer.echo("PASS authenticated smoke session")
    return opener, headers


def _api_json(
    opener: urllib.request.OpenerDirector,
    base_url: str,
    headers: dict[str, str],
    method: str,
    path: str,
    payload: Any | None = None,
    *,
    raw_body: bytes | None = None,
    content_type: str | None = None,
    timeout: float = 20.0,
) -> Any:
    hdrs = dict(headers)
    data = raw_body
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        hdrs["Content-Type"] = "application/json"
    elif content_type:
        hdrs["Content-Type"] = content_type
    req = urllib.request.Request(
        f"{base_url.rstrip('/')}{path}", data=data, headers=hdrs, method=method
    )
    with opener.open(req, timeout=timeout) as resp:
        raw = resp.read()
        return json.loads(raw) if raw else None


def run_smoke_suite(
    runner: ShellRunner,
    *,
    target: TargetKind,
    base_url: str = "http://127.0.0.1:8000",
    namespace: str = "vernier",
    release: str = "vernier",
    compose_file: str = "compose.yaml",
    kubectl: str = "kubectl",
    api_key: str | None = None,
    admin_email: str | None = None,
    admin_password: str | None = None,
    skip_phase5: bool = False,
) -> None:
    """Run full end-to-end health, isolation, hot-reload, export, and Phase 5 smoke checks."""
    base = base_url.rstrip("/")

    if target == "k8s":
        safe_exec_echo(runner, f"Running helm test ({release} in {namespace})")
        runner.run(["helm", "test", release, "--namespace", namespace, "--logs"])

    safe_exec_echo(runner, "Verifying vernier-harness holds zero forbidden secrets")
    runner.run(
        _exec_argv(target, "vernier-harness", namespace=namespace, kubectl=kubectl, compose_file=compose_file),
        input_bytes=_HARNESS_SECRET_PROBE.encode("utf-8"),
    )

    safe_exec_echo(runner, "Verifying vernier-sandbox isolation and egress guard")
    runner.run(
        _exec_argv(target, "vernier-sandbox", namespace=namespace, kubectl=kubectl, compose_file=compose_file),
        input_bytes=_SANDBOX_ISOLATION_PROBE.encode("utf-8"),
    )

    safe_exec_echo(runner, f"Verifying Phase 4 PDF/DOCX/SVG stack inside {target} Core")
    runner.run(
        _exec_argv(target, "vernier-core", namespace=namespace, kubectl=kubectl, compose_file=compose_file),
        input_bytes=_EXPORT_STACK_PROBE.encode("utf-8"),
    )

    if runner.dry_run:
        typer.echo(f"[dry-run] GET {base}/readyz")
        typer.echo(f"[dry-run] POST {base}/v1/plugins/install (smoke-skill.zip) + /approve")
        typer.echo(f"[dry-run] PUT {base}/v1/admin/settings/limits round-trip + restore")
        typer.echo(f"[dry-run] GET {base}/v1/models/available + disallowed model_id -> 403")
        typer.echo(f"[dry-run] GET {base}/v1/projects/prj_default/report/blueprint")
        if not skip_phase5:
            typer.echo(f"[dry-run] GET {base}/v1/onboarding/starter-packs (expect 3)")
            typer.echo(f"[dry-run] POST {base}/v1/skills/dry-run (Tier A + Tier B syntax)")
            typer.echo(f"[dry-run] POST {base}/v1/onboarding/starter-packs/procurement_dossier/launch")
        runner.run(_logs_argv(target, "vernier-harness", namespace=namespace, kubectl=kubectl, compose_file=compose_file))
        typer.echo(f"==> {target} smoke test dry-run complete")
        return

    safe_exec_echo(runner, f"Checking external readiness at {base}/readyz")
    with urllib.request.urlopen(f"{base}/readyz", timeout=15) as resp:
        typer.echo(resp.read().decode("utf-8"))

    opener, headers = _make_api_opener(
        base, api_key=api_key, admin_email=admin_email, admin_password=admin_password
    )

    # 1. Zero-restart plugin hot-reload
    zip_bytes = _build_smoke_skill_zip()
    boundary = "----VernierSmokeBoundary"
    body = (
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="file"; filename="smoke-skill.zip"\r\n'
        "Content-Type: application/zip\r\n\r\n"
    ).encode() + zip_bytes + (
        f"\r\n--{boundary}\r\n"
        'Content-Disposition: form-data; name="scope"\r\n\r\nproject\r\n'
        f"--{boundary}--\r\n"
    ).encode()
    installed = _api_json(
        opener,
        base,
        headers,
        "POST",
        "/v1/plugins/install",
        raw_body=body,
        content_type=f"multipart/form-data; boundary={boundary}",
    )
    plugin_id = installed["plugin"]["plugin_id"]
    approved = _api_json(opener, base, headers, "POST", f"/v1/plugins/{plugin_id}/approve")
    if approved.get("status") != "active":
        raise RuntimeError(f"smoke plugin did not activate: {approved}")
    typer.echo(f"PASS plugin {plugin_id} installed and approved -> active")

    # 2. v2.1 runtime settings reload & restore + model allowlist + blueprint
    orig = _api_json(opener, base, headers, "GET", "/v1/admin/settings/limits")
    updated = dict(orig)
    updated["max_steps"] = 9 if orig.get("max_steps") != 9 else 10
    saved = _api_json(opener, base, headers, "PUT", "/v1/admin/settings/limits", updated)
    if saved.get("max_steps") != updated["max_steps"]:
        raise RuntimeError(f"runtime limits update failed: {saved}")
    _api_json(opener, base, headers, "PUT", "/v1/admin/settings/limits", orig)
    typer.echo("PASS updated and restored /v1/admin/settings/limits")

    models = _api_json(opener, base, headers, "GET", "/v1/models/available")
    if not isinstance(models, list) or not models:
        raise RuntimeError(f"expected >=1 model from /v1/models/available, got {models}")
    typer.echo(f"PASS /v1/models/available returned {len(models)} model(s)")

    thread = _api_json(opener, base, headers, "POST", "/v1/threads", {"title": "smoke-model-check"})
    try:
        _api_json(
            opener,
            base,
            headers,
            "POST",
            f"/v1/threads/{thread['id']}/runs",
            {"prompt": "test", "model_id": "disallowed/model"},
        )
        raise RuntimeError("expected HTTP 403 for disallowed model_id")
    except urllib.error.HTTPError as exc:
        if exc.code != 403:
            raise RuntimeError(f"expected HTTP 403 for disallowed model_id, got {exc.code}") from exc
    typer.echo("PASS disallowed model_id rejected with HTTP 403")

    bp = _api_json(opener, base, headers, "GET", "/v1/projects/prj_default/report/blueprint")
    slots = bp.get("slots") if isinstance(bp, dict) else None
    if not isinstance(slots, list) or not slots:
        raise RuntimeError(f"unexpected blueprint payload: {bp}")
    typer.echo(f"PASS /v1/projects/prj_default/report/blueprint returned {len(slots)} slot(s)")

    # 3. Phase 5 starter packs + dry-run validation
    if not skip_phase5:
        packs = _api_json(opener, base, headers, "GET", "/v1/onboarding/starter-packs")
        if not isinstance(packs, list) or len(packs) < 3:
            raise RuntimeError(f"expected 3 starter packs, got {packs}")
        typer.echo(f"PASS /v1/onboarding/starter-packs returned {len(packs)} pack(s)")

        dry_a = _api_json(
            opener,
            base,
            headers,
            "POST",
            "/v1/skills/dry-run",
            {
                "name": "smoke-playbook",
                "description": "Smoke validation check.",
                "instructions": ["List available sources.", "Summarize findings with citations."],
                "allowed_tools": ["list_sources"],
            },
        )
        if not dry_a.get("ok"):
            raise RuntimeError(f"Tier A dry-run failed: {dry_a}")
        dry_b = _api_json(
            opener,
            base,
            headers,
            "POST",
            "/v1/skills/dry-run",
            {
                "name": "smoke-script-playbook",
                "description": "Sandbox syntax smoke test.",
                "instructions": ["Run helper script."],
                "allowed_tools": ["list_sources"],
                "script_filename": "helper.py",
                "script_content": "def add(a: int, b: int) -> int:\n    return a + b\n",
            },
        )
        if not dry_b.get("ok"):
            raise RuntimeError(f"Tier B dry-run failed: {dry_b}")
        typer.echo(
            f"PASS /v1/skills/dry-run Tier A + Tier B (checked_in={dry_b.get('syntax_checked_in')})"
        )

        t0 = time.monotonic()
        launched = _api_json(
            opener,
            base,
            headers,
            "POST",
            "/v1/onboarding/starter-packs/procurement_dossier/launch",
            {"project_name": "Smoke Test Dossier"},
        )
        elapsed = time.monotonic() - t0
        if not launched.get("report_id") or len(launched.get("playbook_ids") or []) < 2:
            raise RuntimeError(f"unexpected starter pack launch response: {launched}")
        typer.echo(
            f"PASS starter pack launched in {elapsed:.2f}s "
            f"(project={launched['project_id']}, playbooks={len(launched['playbook_ids'])})"
        )

    time.sleep(2)
    logs_res = runner.run(
        _logs_argv(target, "vernier-harness", namespace=namespace, kubectl=kubectl, compose_file=compose_file),
        capture=True,
        check=False,
    )
    for marker in ("plugin.reloaded", "settings.reloaded"):
        if marker in logs_res.stdout:
            typer.echo(f"PASS harness log confirmed {marker}")
        else:
            typer.echo(f"WARN {marker} not seen yet in harness logs")

    typer.echo(f"==> {target} smoke test complete")

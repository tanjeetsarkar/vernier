"""`vernier k8s` — unified lifecycle, secrets, diagnostics, smoke tests, and teardown for K8s/kind."""

from __future__ import annotations

import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Annotated

import typer

from omni_bi.ops.runner import (
    OpsCommandError,
    ShellRunner,
    confirm_destructive,
    generate_crypto_secrets,
    parse_env_file,
    resolve_tool,
    safe_exec_echo,
)
from omni_bi.ops.smoke import run_smoke_suite

k8s_app = typer.Typer(
    help="Manage local kind + Helm or remote Kubernetes deployments (up, pause, wipe, smoke).",
    no_args_is_help=True,
)
secrets_app = typer.Typer(
    help="Create or rotate split least-privilege Kubernetes Secrets without printing values.",
    no_args_is_help=True,
)
k8s_app.add_typer(secrets_app, name="secrets")

_INGRESS_NGINX_KIND_URL = (
    "https://raw.githubusercontent.com/kubernetes/ingress-nginx/main/deploy/static/provider/kind/deploy.yaml"
)
_APP_DEPLOYS = ("vernier-core", "vernier-worker", "vernier-harness", "vernier-sandbox", "searxng", "docling")
_STATEFUL_SETS = ("vernier-pg", "vernier-redis", "vernier-minio")
_UPSTREAM_IMAGES = (
    "pgvector/pgvector:pg17",
    "redis:7.4-alpine",
    "cgr.dev/chainguard/minio:latest",
    "searxng/searxng:latest",
)
_DOCLING_IMAGE = "quay.io/docling-project/docling-serve:latest"


def _kubectl() -> str:
    return resolve_tool("kubectl") or "kubectl"


def _scale_if_exists(
    runner: ShellRunner, kubectl: str, namespace: str, kind_res: str, name: str, replicas: int
) -> None:
    if runner.dry_run:
        runner.run([kubectl, "-n", namespace, "scale", f"{kind_res}/{name}", f"--replicas={replicas}"])
        return
    probe = runner.run([kubectl, "-n", namespace, "get", kind_res, name], check=False, capture=True)
    if probe.returncode == 0:
        runner.run([kubectl, "-n", namespace, "scale", f"{kind_res}/{name}", f"--replicas={replicas}"])


def _apply_secret_from_pairs(
    runner: ShellRunner,
    kubectl: str,
    namespace: str,
    secret_name: str,
    pairs: dict[str, str],
) -> None:
    argv = [kubectl, "-n", namespace, "create", "secret", "generic", secret_name]
    for k, v in pairs.items():
        argv.append(f"--from-literal={k}={v}")
    argv.extend(["--dry-run=client", "-o", "yaml"])
    redact = list(pairs.values())
    if runner.dry_run:
        runner.run(argv, redact_values=redact)
        runner.run([kubectl, "apply", "-f", "-"])
        return
    rendered = runner.run(argv, capture=True, redact_values=redact)
    runner.run([kubectl, "apply", "-f", "-"], input_bytes=rendered.stdout.encode("utf-8"))


def _ensure_namespace_and_secrets(
    runner: ShellRunner,
    kubectl: str,
    namespace: str,
    *,
    force_rotate: bool = False,
) -> None:
    if runner.dry_run:
        runner.run([kubectl, "create", "namespace", namespace, "--dry-run=client", "-o", "yaml"])
        runner.run([kubectl, "apply", "-f", "-"])
    else:
        ns_yaml = runner.run(
            [kubectl, "create", "namespace", namespace, "--dry-run=client", "-o", "yaml"],
            capture=True,
        )
        runner.run([kubectl, "apply", "-f", "-"], input_bytes=ns_yaml.stdout.encode("utf-8"))

    if not force_rotate and not runner.dry_run:
        exists = runner.run(
            [kubectl, "-n", namespace, "get", "secret", "vernier-core-secrets"],
            check=False,
            capture=True,
        )
        if exists.returncode == 0:
            return

    generated = generate_crypto_secrets()
    db_url = "postgresql+asyncpg://vernier:changeme@vernier-pg:5432/vernier"
    redis_url = "redis://vernier-redis:6379/0"
    _apply_secret_from_pairs(
        runner,
        kubectl,
        namespace,
        "vernier-core-secrets",
        {
            **generated,
            "OMNI_DATABASE_URL": db_url,
            "REDIS_URL": redis_url,
            "S3_ACCESS_KEY": "minioadmin",
            "S3_SECRET_KEY": "minioadmin",
            "LLM_API_KEY": os.environ.get("LLM_API_KEY", ""),
            "OMNI_API_KEY": os.environ.get("OMNI_API_KEY", ""),
        },
    )
    _apply_secret_from_pairs(
        runner,
        kubectl,
        namespace,
        "vernier-harness-secrets",
        {
            "OMNI_DATABASE_URL": db_url,
            "REDIS_URL": redis_url,
            "INTERNAL_SERVICE_TOKEN": generated["INTERNAL_SERVICE_TOKEN"],
            "LLM_API_KEY": "",
        },
    )


def _ensure_kind_running(
    runner: ShellRunner, kubectl: str, cluster: str, kind_config: Path, *, resume_only: bool
) -> None:
    node = f"{cluster}-control-plane"
    clusters = runner.run(["kind", "get", "clusters"], capture=True, check=False)
    exists = cluster in clusters.stdout.splitlines() if not runner.dry_run else resume_only
    if not exists:
        if resume_only:
            raise OpsCommandError(f"kind cluster '{cluster}' does not exist; run `vernier k8s up` first")
        safe_exec_echo(runner, f"Creating kind cluster '{cluster}'")
        runner.run(["kind", "create", "cluster", "--name", cluster, "--config", str(kind_config)])
        return

    state = runner.run(
        ["docker", "inspect", "-f", "{{.State.Running}}", node],
        capture=True,
        check=False,
    )
    if state.stdout.strip() == "false":
        safe_exec_echo(runner, f"Restarting stopped kind node container '{node}'")
        runner.run(["docker", "start", node])
    if runner.dry_run:
        return
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        res = runner.run(
            [kubectl, "--context", f"kind-{cluster}", "get", "--raw=/readyz"],
            capture=True,
            check=False,
        )
        if res.returncode == 0:
            runner.run([kubectl, "config", "use-context", f"kind-{cluster}"], capture=True)
            return
        time.sleep(2)
    raise OpsCommandError("Kubernetes API server did not become ready within 120s")


def _print_readyz(base_url: str, runner: ShellRunner) -> None:
    if runner.dry_run:
        typer.echo(f"[dry-run] GET {base_url.rstrip('/')}/readyz")
        return
    try:
        with urllib.request.urlopen(f"{base_url.rstrip('/')}/readyz", timeout=6) as resp:
            typer.echo(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        typer.echo(f"WARN {base_url}/readyz not ready yet: {exc}")


@k8s_app.command("up")
def k8s_up(
    cluster: Annotated[str, typer.Option("--cluster", help="kind cluster name")] = "vernier-local",
    namespace: Annotated[str, typer.Option("--namespace", "-n", help="Kubernetes namespace")] = "vernier",
    release: Annotated[str, typer.Option("--release", help="Helm release name")] = "vernier",
    chart: Annotated[Path, typer.Option("--chart", help="Helm chart directory")] = Path("charts/vernier"),
    values: Annotated[Path, typer.Option("-f", "--values", help="Helm values file")] = Path(
        "charts/vernier/values-local.yaml"
    ),
    kind_config: Annotated[Path, typer.Option("--kind-config", help="kind config YAML")] = Path(
        "deploy/kind/kind-config.yaml"
    ),
    base_url: Annotated[str, typer.Option("--base-url", help="External API/UI URL")] = "http://127.0.0.1:8000",
    skip_build: Annotated[bool, typer.Option("--skip-build", help="Skip Docker builds")] = False,
    no_load: Annotated[bool, typer.Option("--no-load", help="Skip loading images into kind")] = False,
    skip_ingress: Annotated[bool, typer.Option("--skip-ingress", help="Skip ingress-nginx setup")] = False,
    preload_docling: Annotated[
        bool, typer.Option("--preload-docling", help="Stream ~9.2 GB docling-serve image if cached")
    ] = False,
    harness_replicas: Annotated[
        int | None, typer.Option("--harness-replicas", min=1, help="Override harness.replicas")
    ] = None,
    timeout: Annotated[str, typer.Option("--timeout", help="Helm wait timeout")] = "6m",
    with_smoke: Annotated[bool, typer.Option("--with-smoke", help="Run smoke suite after deploy")] = False,
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Print commands without executing")] = False,
) -> None:
    """Build images, bootstrap local kind + ingress-nginx, create split secrets, and deploy Helm."""
    runner = ShellRunner(dry_run=dry_run)
    kubectl = _kubectl()
    try:
        runner.require_tools("docker", "kind", "helm", kubectl)
        if not dry_run and not values.is_file():
            raise OpsCommandError(f"Helm values file not found: {values}")
        _ensure_kind_running(runner, kubectl, cluster, kind_config, resume_only=False)

        if not skip_ingress:
            safe_exec_echo(runner, "Installing/verifying ingress-nginx")
            runner.run([kubectl, "apply", "-f", _INGRESS_NGINX_KIND_URL])
            runner.run(
                [
                    kubectl,
                    "wait",
                    "--namespace",
                    "ingress-nginx",
                    "--for=condition=ready",
                    "pod",
                    "--selector=app.kubernetes.io/component=controller",
                    "--timeout=180s",
                ]
            )

        if not skip_build and not no_load:
            safe_exec_echo(runner, "Building core, harness, and sandbox images")
            runner.run(["docker", "build", "-f", "Dockerfile", "-t", "vernier/core:dev", "."])
            runner.run(["docker", "build", "-f", "Dockerfile.harness", "-t", "vernier/harness:dev", "."])
            runner.run(["docker", "build", "-f", "Dockerfile.sandbox", "-t", "vernier/sandbox:dev", "."])

        if not no_load:
            safe_exec_echo(runner, f"Loading Vernier images into kind '{cluster}'")
            runner.run(
                [
                    "kind",
                    "load",
                    "docker-image",
                    "vernier/core:dev",
                    "vernier/harness:dev",
                    "vernier/sandbox:dev",
                    "--name",
                    cluster,
                ]
            )
            node = f"{cluster}-control-plane"
            extras = [*_UPSTREAM_IMAGES, *([_DOCLING_IMAGE] if preload_docling else [])]
            for img in extras:
                present = runner.run(["docker", "image", "inspect", img], check=False, capture=True)
                if runner.dry_run or present.returncode == 0:
                    runner.pipe(
                        ["docker", "save", img],
                        ["docker", "exec", "-i", node, "ctr", "--namespace=k8s.io", "images", "import", "-"],
                    )

        safe_exec_echo(runner, f"Ensuring namespace '{namespace}' and split least-privilege secrets")
        _ensure_namespace_and_secrets(runner, kubectl, namespace)

        helm_argv = [
            "helm",
            "upgrade",
            "--install",
            release,
            str(chart),
            "--namespace",
            namespace,
            "-f",
            str(values),
            "--wait",
            "--timeout",
            timeout,
        ]
        if harness_replicas is not None:
            helm_argv.extend(["--set", f"harness.replicas={harness_replicas}"])
        safe_exec_echo(runner, f"Deploying Helm release '{release}'")
        runner.run(helm_argv)
        _print_readyz(base_url, runner)

        if with_smoke:
            run_smoke_suite(
                runner,
                target="k8s",
                base_url=base_url,
                namespace=namespace,
                release=release,
                kubectl=kubectl,
                api_key=os.environ.get("OMNI_API_KEY"),
                admin_email=os.environ.get("SMOKE_ADMIN_EMAIL"),
                admin_password=os.environ.get("SMOKE_ADMIN_PASSWORD"),
            )
        typer.echo(
            f"\nVernier ready at {base_url} | pause: `vernier k8s pause` | stop node: `vernier k8s stop-cluster`"
        )
    except (OpsCommandError, RuntimeError) as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(1) from exc


@k8s_app.command("resume")
def k8s_resume(
    cluster: Annotated[str, typer.Option("--cluster")] = "vernier-local",
    namespace: Annotated[str, typer.Option("--namespace", "-n")] = "vernier",
    harness_replicas: Annotated[int, typer.Option("--harness-replicas", min=1)] = 1,
    timeout: Annotated[str, typer.Option("--timeout")] = "6m",
    base_url: Annotated[str, typer.Option("--base-url")] = "http://127.0.0.1:8000",
    dry_run: Annotated[bool, typer.Option("--dry-run")] = False,
) -> None:
    """Fast resume after `pause` or `stop-cluster` without rebuilding or upgrading Helm."""
    runner = ShellRunner(dry_run=dry_run)
    kubectl = _kubectl()
    try:
        runner.require_tools("docker", "kind", kubectl)
        _ensure_kind_running(runner, kubectl, cluster, Path("deploy/kind/kind-config.yaml"), resume_only=True)
        for sts in _STATEFUL_SETS:
            _scale_if_exists(runner, kubectl, namespace, "statefulset", sts, 1)
            runner.run(
                [kubectl, "-n", namespace, "wait", "--for=condition=ready", "pod", "-l", f"app={sts}", f"--timeout={timeout}"],
                check=False,
            )
        for deploy in _APP_DEPLOYS:
            reps = harness_replicas if deploy == "vernier-harness" else 1
            _scale_if_exists(runner, kubectl, namespace, "deployment", deploy, reps)
        for deploy in _APP_DEPLOYS[:4]:
            runner.run([kubectl, "-n", namespace, "rollout", "status", f"deployment/{deploy}", f"--timeout={timeout}"], check=False)
        _print_readyz(base_url, runner)
    except OpsCommandError as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(1) from exc


@k8s_app.command("pause")
def k8s_pause(
    namespace: Annotated[str, typer.Option("--namespace", "-n")] = "vernier",
    include_stateful: Annotated[
        bool, typer.Option("--include-stateful", help="Also scale Postgres/Redis/MinIO StatefulSets to 0")
    ] = False,
    dry_run: Annotated[bool, typer.Option("--dry-run")] = False,
) -> None:
    """Scale app deployments to 0 safely (all PVCs, secrets, and cluster remain intact)."""
    runner = ShellRunner(dry_run=dry_run)
    kubectl = _kubectl()
    try:
        runner.require_tools(kubectl)
        for deploy in _APP_DEPLOYS:
            _scale_if_exists(runner, kubectl, namespace, "deployment", deploy, 0)
        if include_stateful:
            for sts in _STATEFUL_SETS:
                _scale_if_exists(runner, kubectl, namespace, "statefulset", sts, 0)
        typer.echo("Paused. Resume anytime with `vernier k8s resume`.")
    except OpsCommandError as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(1) from exc


@k8s_app.command("stop-cluster")
def k8s_stop_cluster(
    cluster: Annotated[str, typer.Option("--cluster")] = "vernier-local",
    dry_run: Annotated[bool, typer.Option("--dry-run")] = False,
) -> None:
    """Stop the local kind Docker node container (frees CPU/RAM; preserves disk state & PVCs)."""
    runner = ShellRunner(dry_run=dry_run)
    try:
        runner.require_tools("docker")
        runner.run(["docker", "stop", f"{cluster}-control-plane"])
        typer.echo("Cluster node stopped. Resume anytime with `vernier k8s resume`.")
    except OpsCommandError as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(1) from exc


@secrets_app.command("sync")
def k8s_secrets_sync(
    namespace: Annotated[str, typer.Option("--namespace", "-n")] = "vernier",
    core_env: Annotated[Path | None, typer.Option("--core-env", help="Path to 0600 .env.core")] = None,
    harness_env: Annotated[Path | None, typer.Option("--harness-env", help="Path to 0600 .env.harness")] = None,
    llm_key_stdin: Annotated[bool, typer.Option("--llm-key-stdin", help="Read LLM_API_KEY from stdin")] = False,
    restart: Annotated[bool, typer.Option("--restart", help="Rollout-restart deployments after update")] = True,
    dry_run: Annotated[bool, typer.Option("--dry-run")] = False,
) -> None:
    """Create or rotate split least-privilege K8s Secrets from env files or generated keys."""
    runner = ShellRunner(dry_run=dry_run)
    kubectl = _kubectl()
    try:
        runner.require_tools(kubectl)
        if core_env is None and harness_env is None:
            _ensure_namespace_and_secrets(runner, kubectl, namespace, force_rotate=True)
        else:
            if core_env is not None:
                pairs = parse_env_file(core_env)
                if llm_key_stdin:
                    pairs["LLM_API_KEY"] = sys.stdin.read().strip()
                _apply_secret_from_pairs(runner, kubectl, namespace, "vernier-core-secrets", pairs)
            if harness_env is not None:
                pairs = parse_env_file(harness_env)
                _apply_secret_from_pairs(runner, kubectl, namespace, "vernier-harness-secrets", pairs)
        if restart:
            runner.run(
                [kubectl, "-n", namespace, "rollout", "restart", "deploy/vernier-core", "deploy/vernier-worker", "deploy/vernier-harness"]
            )
    except OpsCommandError as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(1) from exc


@k8s_app.command("upgrade")
def k8s_upgrade(
    values: Annotated[list[Path], typer.Option("-f", "--values", help="Values file(s)")],
    namespace: Annotated[str, typer.Option("--namespace", "-n")] = "vernier",
    release: Annotated[str, typer.Option("--release")] = "vernier",
    chart: Annotated[Path, typer.Option("--chart")] = Path("charts/vernier"),
    set_value: Annotated[list[str] | None, typer.Option("--set", help="Extra Helm --set k=v")] = None,
    timeout: Annotated[str, typer.Option("--timeout")] = "8m",
    dry_run: Annotated[bool, typer.Option("--dry-run")] = False,
) -> None:
    """Run a safe Helm v4 upgrade with `--rollback-on-failure`."""
    runner = ShellRunner(dry_run=dry_run)
    try:
        runner.require_tools("helm")
        argv = ["helm", "upgrade", release, str(chart), "--namespace", namespace]
        for vf in values:
            argv.extend(["-f", str(vf)])
        for kv in set_value or ():
            argv.extend(["--set", kv])
        argv.extend(["--rollback-on-failure", "--timeout", timeout])
        runner.run(argv)
    except OpsCommandError as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(1) from exc


@k8s_app.command("rollback")
def k8s_rollback(
    revision: Annotated[int | None, typer.Argument(help="Revision number (omit to show history)")] = None,
    namespace: Annotated[str, typer.Option("--namespace", "-n")] = "vernier",
    release: Annotated[str, typer.Option("--release")] = "vernier",
    dry_run: Annotated[bool, typer.Option("--dry-run")] = False,
) -> None:
    """Inspect Helm release history or roll back to a specific revision."""
    runner = ShellRunner(dry_run=dry_run)
    try:
        runner.require_tools("helm")
        if revision is None:
            runner.run(["helm", "history", release, "-n", namespace])
        else:
            runner.run(["helm", "rollback", release, str(revision), "-n", namespace, "--wait"])
    except OpsCommandError as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(1) from exc


@k8s_app.command("status")
def k8s_status(
    namespace: Annotated[str, typer.Option("--namespace", "-n")] = "vernier",
    release: Annotated[str, typer.Option("--release")] = "vernier",
    base_url: Annotated[str, typer.Option("--base-url")] = "http://127.0.0.1:8000",
    queues: Annotated[bool, typer.Option("--queues", help="Show Redis Streams + Postgres summary")] = False,
    logs: Annotated[bool, typer.Option("--logs", help="Include recent pod logs")] = False,
    tail: Annotated[int, typer.Option("--tail", min=1)] = 40,
    dry_run: Annotated[bool, typer.Option("--dry-run")] = False,
) -> None:
    """Show Helm release, workloads, PVCs, Ingress, /readyz, and optional queues/logs."""
    runner = ShellRunner(dry_run=dry_run)
    kubectl = _kubectl()
    try:
        runner.require_tools("helm", kubectl)
        runner.run(["helm", "list", "-n", namespace], check=False)
        runner.run(
            [kubectl, "-n", namespace, "get", "deploy,sts,pods,svc,pvc,jobs,ingress,networkpolicy"],
            check=False,
        )
        _print_readyz(base_url, runner)
        if queues:
            _show_queues(runner, kubectl, namespace)
        if logs:
            for app_name in _APP_DEPLOYS[:4]:
                safe_exec_echo(runner, f"Recent logs: {app_name}")
                runner.run(
                    [kubectl, "-n", namespace, "logs", "-l", f"app={app_name}", f"--tail={tail}", "--prefix=true"],
                    check=False,
                )
    except OpsCommandError as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(1) from exc


def _show_queues(runner: ShellRunner, kubectl: str, namespace: str) -> None:
    safe_exec_echo(runner, "Redis Streams depths & DLQ")
    redis_cmds = (
        b"XLEN vernier:jobs:harness:run\n"
        b"XLEN vernier:jobs:harness:batch\n"
        b"XLEN vernier:jobs:worker\n"
        b"XLEN vernier:learning:completed\n"
        b"XLEN vernier:jobs:dlq\n"
    )
    runner.run(
        [kubectl, "-n", namespace, "exec", "-i", "vernier-redis-0", "--", "redis-cli", "--no-auth-warning"],
        input_bytes=redis_cmds,
        check=False,
    )
    safe_exec_echo(runner, "Postgres schema & workload counts")
    sql = (
        "SELECT key, value FROM meta WHERE key IN ('schema_version','worker_heartbeat'); "
        "SELECT status, COUNT(*) FROM runs GROUP BY status; "
        "SELECT batch_id, job_type, status, completed_items, failed_items FROM batch_jobs ORDER BY created_at DESC LIMIT 5;"
    )
    runner.run(
        [kubectl, "-n", namespace, "exec", "vernier-pg-0", "--", "psql", "-U", "vernier", "-d", "vernier", "-c", sql],
        check=False,
    )


@k8s_app.command("queues")
def k8s_queues(
    namespace: Annotated[str, typer.Option("--namespace", "-n")] = "vernier",
    dry_run: Annotated[bool, typer.Option("--dry-run")] = False,
) -> None:
    """Inspect Redis Stream queue depths/DLQ and Postgres schema/run/batch state."""
    runner = ShellRunner(dry_run=dry_run)
    kubectl = _kubectl()
    try:
        runner.require_tools(kubectl)
        _show_queues(runner, kubectl, namespace)
    except OpsCommandError as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(1) from exc


@k8s_app.command("logs")
def k8s_logs(
    service: Annotated[str, typer.Argument(help="core | worker | harness | sandbox | searxng | docling")] = "core",
    namespace: Annotated[str, typer.Option("--namespace", "-n")] = "vernier",
    tail: Annotated[int, typer.Option("--tail", min=1)] = 100,
    previous: Annotated[bool, typer.Option("--previous", help="Show logs from previous crashed container")] = False,
    follow: Annotated[bool, typer.Option("--follow", "-f")] = False,
    dry_run: Annotated[bool, typer.Option("--dry-run")] = False,
) -> None:
    """Tail logs for a Vernier Kubernetes workload."""
    runner = ShellRunner(dry_run=dry_run)
    kubectl = _kubectl()
    label = service if service in ("searxng", "docling") else f"vernier-{service.removeprefix('vernier-')}"
    try:
        runner.require_tools(kubectl)
        argv = [kubectl, "-n", namespace, "logs", "-l", f"app={label}", f"--tail={tail}", "--prefix=true"]
        if previous:
            argv.append("--previous")
        if follow:
            argv.append("-f")
        runner.run(argv)
    except OpsCommandError as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(1) from exc


@k8s_app.command("uninstall")
def k8s_uninstall(
    namespace: Annotated[str, typer.Option("--namespace", "-n")] = "vernier",
    release: Annotated[str, typer.Option("--release")] = "vernier",
    dry_run: Annotated[bool, typer.Option("--dry-run")] = False,
) -> None:
    """Uninstall Helm release while preserving PVCs, Secrets, Namespace, and ingress-nginx."""
    runner = ShellRunner(dry_run=dry_run)
    try:
        runner.require_tools("helm")
        runner.run(["helm", "uninstall", release, "--namespace", namespace])
        typer.echo(
            "Kept: PVCs, Secrets, Namespace, ingress-nginx, and cluster. "
            "Use `vernier k8s wipe --purge-namespace` to remove data and namespace."
        )
    except OpsCommandError as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(1) from exc


@k8s_app.command("wipe")
def k8s_wipe(
    namespace: Annotated[str, typer.Option("--namespace", "-n")] = "vernier",
    release: Annotated[str, typer.Option("--release")] = "vernier",
    purge_namespace: Annotated[
        bool, typer.Option("--purge-namespace", help="Also delete Secrets, ConfigMaps, and Namespace")
    ] = False,
    yes: Annotated[bool, typer.Option("-y", "--yes")] = False,
    dry_run: Annotated[bool, typer.Option("--dry-run")] = False,
) -> None:
    """DESTRUCTIVE: Uninstall release and delete all PVCs (and optionally entire namespace)."""
    runner = ShellRunner(dry_run=dry_run)
    kubectl = _kubectl()
    items = [f"Helm release: {release} (namespace: {namespace})", f"All PVCs in namespace '{namespace}'"]
    if purge_namespace:
        items.append(f"All Secrets, ConfigMaps, and namespace '{namespace}'")
    try:
        runner.require_tools("helm", kubectl)
        if not confirm_destructive(
            f"Permanently delete Vernier data in namespace '{namespace}'?",
            items,
            assume_yes=yes,
            dry_run=dry_run,
        ):
            typer.echo("Aborted.")
            return
        runner.run(["helm", "uninstall", release, "--namespace", namespace], check=False)
        runner.run([kubectl, "-n", namespace, "delete", "pvc", "--all", "--ignore-not-found"])
        if purge_namespace:
            runner.run([kubectl, "delete", "namespace", namespace, "--ignore-not-found"])
        typer.echo(f"Wipe complete for namespace '{namespace}'.")
    except OpsCommandError as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(1) from exc


@k8s_app.command("delete-cluster")
def k8s_delete_cluster(
    cluster: Annotated[str, typer.Option("--cluster")] = "vernier-local",
    clean_images: Annotated[
        bool, typer.Option("--clean-images", help="Also remove local vernier/*:dev Docker images")
    ] = False,
    yes: Annotated[bool, typer.Option("-y", "--yes")] = False,
    dry_run: Annotated[bool, typer.Option("--dry-run")] = False,
) -> None:
    """DESTRUCTIVE: Delete the local kind cluster (and optionally local Vernier images)."""
    runner = ShellRunner(dry_run=dry_run)
    items = [f"kind cluster: {cluster} (destroys all local cluster state and PVCs)"]
    if clean_images:
        items.append("local images: vernier/core:dev, vernier/harness:dev, vernier/sandbox:dev")
    try:
        runner.require_tools("kind", *(["docker"] if clean_images else ()))
        if not confirm_destructive(
            f"Permanently DELETE local kind cluster '{cluster}'?",
            items,
            assume_yes=yes,
            dry_run=dry_run,
        ):
            typer.echo("Aborted.")
            return
        runner.run(["kind", "delete", "cluster", "--name", cluster])
        if clean_images:
            runner.run(
                ["docker", "image", "rm", "-f", "vernier/core:dev", "vernier/harness:dev", "vernier/sandbox:dev"],
                check=False,
            )
    except OpsCommandError as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(1) from exc


@k8s_app.command("smoke")
def k8s_smoke(
    namespace: Annotated[str, typer.Option("--namespace", "-n")] = "vernier",
    release: Annotated[str, typer.Option("--release")] = "vernier",
    base_url: Annotated[str, typer.Option("--base-url")] = "http://127.0.0.1:8000",
    api_key: Annotated[str | None, typer.Option("--api-key", envvar="OMNI_API_KEY")] = None,
    admin_email: Annotated[str | None, typer.Option("--admin-email", envvar="SMOKE_ADMIN_EMAIL")] = None,
    admin_password: Annotated[
        str | None, typer.Option("--admin-password", envvar="SMOKE_ADMIN_PASSWORD")
    ] = None,
    skip_phase5: Annotated[bool, typer.Option("--skip-phase5")] = False,
    dry_run: Annotated[bool, typer.Option("--dry-run")] = False,
) -> None:
    """Run the full end-to-end smoke test suite against Kubernetes."""
    runner = ShellRunner(dry_run=dry_run)
    kubectl = _kubectl()
    try:
        runner.require_tools("helm", kubectl)
        run_smoke_suite(
            runner,
            target="k8s",
            base_url=base_url,
            namespace=namespace,
            release=release,
            kubectl=kubectl,
            api_key=api_key,
            admin_email=admin_email,
            admin_password=admin_password,
            skip_phase5=skip_phase5,
        )
    except (OpsCommandError, RuntimeError) as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(1) from exc

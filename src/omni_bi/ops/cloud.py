"""`vernier cloud` — GCP GKE deployment/teardown plus EKS & AKS blueprint planners."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Annotated, Literal

import typer

from omni_bi.ops.runner import (
    OpsCommandError,
    ShellRunner,
    confirm_destructive,
    format_yaml_block,
    generate_crypto_secrets,
    parse_env_file,
    resolve_tool,
    safe_exec_echo,
)
from omni_bi.ops.smoke import run_smoke_suite

CloudProviderName = Literal["gcp", "eks", "aks"]
CloudTier = Literal["staging", "team", "ha"]

cloud_app = typer.Typer(
    help="Deploy, pause, audit, and cleanly destroy Vernier on cloud Kubernetes (GCP GKE; EKS/AKS plans).",
    no_args_is_help=True,
)

_GCP_APIS = (
    "container.googleapis.com",
    "artifactregistry.googleapis.com",
    "sqladmin.googleapis.com",
    "redis.googleapis.com",
    "secretmanager.googleapis.com",
    "servicenetworking.googleapis.com",
)
_GCP_SECRET_MAP = (
    ("OMNI_BI_MASTER_KEY", "vernier-master-key"),
    ("INTERNAL_JWT_SECRET", "vernier-internal-jwt"),
    ("INTERNAL_SERVICE_TOKEN", "vernier-internal-svc"),
    ("OMNI_DATABASE_URL", "vernier-db-url"),
    ("REDIS_URL", "vernier-redis-url"),
    ("S3_ACCESS_KEY", "vernier-s3-access"),
    ("S3_SECRET_KEY", "vernier-s3-secret"),
    ("LLM_API_KEY", "vernier-llm-key"),
)


def _kubectl() -> str:
    return resolve_tool("kubectl") or "kubectl"


def _gcp_registry(project: str, region: str, repo: str) -> str:
    return f"{region}-docker.pkg.dev/{project}/{repo}"


def _build_values_doc(
    *,
    provider: CloudProviderName,
    project: str,
    region: str,
    repo: str,
    bucket: str,
    domain: str,
    deployment_mode: str,
    digests: dict[str, str] | None = None,
) -> dict[str, object]:
    dig = digests or {"core": "<CORE_DIGEST>", "harness": "<HARN_DIGEST>", "sandbox": "<SBX_DIGEST>"}
    if provider == "gcp":
        registry = _gcp_registry(project, region, repo)
        s3_endpoint = "https://storage.googleapis.com"
        path_style = "true"
    elif provider == "eks":
        registry = f"<AWS_ACCOUNT_ID>.dkr.ecr.{region}.amazonaws.com/{repo}"
        s3_endpoint = ""
        path_style = "false"
    else:
        registry = f"<ACR_NAME>.azurecr.io/{repo}"
        s3_endpoint = ""
        path_style = "false"
    return {
        "images": {
            svc: {"repository": f"{registry}/{svc}", "digest": dig[svc]}
            for svc in ("core", "harness", "sandbox")
        },
        "env": {
            "deploymentMode": deployment_mode,
            "llmGatewayMode": "core",
            "llmProvider": "openrouter",
            "llmModel": "openai/gpt-4.1-mini",
            "s3EndpointUrl": s3_endpoint,
            "s3Bucket": bucket,
            "s3Region": region,
            "s3UsePathStyle": path_style,
            "s3AutoCreateBucket": "false",
        },
        "sandbox": {
            "runtimeClassName": "gvisor" if provider == "gcp" else "",
            "resources": {
                "requests": {"cpu": "500m", "memory": "512Mi"},
                "limits": {"cpu": "1000m", "memory": "1Gi"},
            },
        },
        "ingress": {
            "blockInternalSnippet": True,
            "hosts": [{"host": domain, "paths": [{"path": "/", "pathType": "Prefix"}]}],
            "tls": [{"secretName": "vernier-tls", "hosts": [domain]}],
        },
    }


def _emit_non_gcp_plan(provider: CloudProviderName, action: str, project: str, region: str, cluster: str) -> None:
    typer.echo(f"==> Blueprint plan for provider='{provider}' action='{action}' (no cloud mutation performed)")
    if provider == "eks":
        typer.echo(f"  Cluster:     eksctl create cluster --name {cluster} --region {region} --managed")
        typer.echo(f"  Registry:    aws ecr create-repository --repository-name vernier --region {region}")
        typer.echo("  Data plane:  RDS PostgreSQL 17 (pgvector) + ElastiCache Redis 7 + S3 versioned bucket")
        typer.echo("  Secrets:     AWS Secrets Manager + External Secrets Operator (IRSA)")
        typer.echo("  Teardown:    helm uninstall -> delete ns/PVCs -> eksctl delete cluster -> empty/delete S3 -> delete RDS/ElastiCache/ECR")
    else:
        typer.echo(f"  Cluster:     az aks create -g {project} -n {cluster} -l {region} --enable-workload-identity")
        typer.echo(f"  Registry:    az acr create -g {project} -n <acr_name> --sku Basic")
        typer.echo("  Data plane:  Azure DB for PostgreSQL 17 + Azure Cache for Redis + Blob Storage (S3 gateway/MinIO)")
        typer.echo("  Secrets:     Azure Key Vault + External Secrets Operator")
        typer.echo("  Teardown:    helm uninstall -> delete ns/PVCs -> az aks delete -> delete DB/Redis/ACR/Storage")


@cloud_app.command("init")
def cloud_init(
    project: Annotated[str, typer.Option("--project", help="GCP project ID / Azure resource group")],
    provider: Annotated[CloudProviderName, typer.Option("--provider")] = "gcp",
    region: Annotated[str, typer.Option("--region")] = "us-central1",
    cluster: Annotated[str, typer.Option("--cluster")] = "vernier-gke",
    repo: Annotated[str, typer.Option("--repo")] = "vernier",
    bucket: Annotated[str | None, typer.Option("--bucket")] = None,
    db_instance: Annotated[str, typer.Option("--db-instance")] = "vernier-pg",
    redis_instance: Annotated[str, typer.Option("--redis-instance")] = "vernier-redis",
    tier: Annotated[CloudTier, typer.Option("--tier", help="staging | team | ha")] = "team",
    dry_run: Annotated[bool, typer.Option("--dry-run")] = False,
) -> None:
    """Provision cloud K8s cluster, registry, PG 17, Redis, object bucket, and ingress add-ons."""
    if provider != "gcp":
        _emit_non_gcp_plan(provider, "init", project, region, cluster)
        return
    runner = ShellRunner(dry_run=dry_run)
    bucket_name = bucket or f"{project}-vernier-data"
    try:
        runner.require_tools("gcloud", "helm")
        runner.run(["gcloud", "config", "set", "project", project])
        runner.run(["gcloud", "services", "enable", *_GCP_APIS])
        runner.run(
            [
                "gcloud",
                "artifacts",
                "repositories",
                "create",
                repo,
                "--repository-format=docker",
                f"--location={region}",
                "--description=Vernier container images",
            ]
        )
        runner.run(
            [
                "gcloud",
                "container",
                "clusters",
                "create-auto",
                cluster,
                f"--region={region}",
                "--release-channel=regular",
            ]
        )
        runner.run(["gcloud", "container", "clusters", "get-credentials", cluster, f"--region={region}"])
        runner.run(["helm", "repo", "add", "ingress-nginx", "https://kubernetes.github.io/ingress-nginx"])
        runner.run(["helm", "repo", "add", "jetstack", "https://charts.jetstack.io"])
        runner.run(["helm", "repo", "update"])
        runner.run(
            ["helm", "upgrade", "--install", "ingress-nginx", "ingress-nginx/ingress-nginx", "-n", "ingress-nginx", "--create-namespace", "--wait"]
        )
        runner.run(
            ["helm", "upgrade", "--install", "cert-manager", "jetstack/cert-manager", "-n", "cert-manager", "--create-namespace", "--set", "crds.enabled=true", "--wait"]
        )
        runner.run(
            ["gcloud", "storage", "buckets", "create", f"gs://{bucket_name}", f"--location={region}", "--uniform-bucket-level-access"]
        )
        runner.run(["gcloud", "storage", "buckets", "update", f"gs://{bucket_name}", "--versioning"])

        if tier != "staging":
            sql_args = [
                "gcloud", "sql", "instances", "create", db_instance,
                "--database-version=POSTGRES_17", "--edition=ENTERPRISE",
                "--tier=db-custom-1-3840" if tier == "team" else "--tier=db-custom-2-7680",
                f"--region={region}", "--storage-type=SSD", "--storage-size=20",
                "--backup-start-time=03:00",
            ]
            if tier == "ha":
                sql_args.append("--availability-type=REGIONAL")
            runner.run(sql_args)
            runner.run(["gcloud", "sql", "databases", "create", "vernier", f"--instance={db_instance}"])
            runner.run(
                [
                    "gcloud", "redis", "instances", "create", redis_instance,
                    "--size=1", f"--region={region}",
                    "--tier=standard" if tier == "ha" else "--tier=basic",
                    "--redis-version=redis_7_2",
                ]
            )
    except OpsCommandError as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(1) from exc


@cloud_app.command("push")
def cloud_push(
    project: Annotated[str, typer.Option("--project")],
    provider: Annotated[CloudProviderName, typer.Option("--provider")] = "gcp",
    region: Annotated[str, typer.Option("--region")] = "us-central1",
    repo: Annotated[str, typer.Option("--repo")] = "vernier",
    tag: Annotated[str, typer.Option("--tag")] = "v2.1.0",
    bucket: Annotated[str | None, typer.Option("--bucket")] = None,
    domain: Annotated[str, typer.Option("--domain")] = "vernier.yourdomain.com",
    deployment_mode: Annotated[Literal["hosted", "self_hosted"], typer.Option("--deployment-mode")] = "hosted",
    write_values: Annotated[Path | None, typer.Option("--write-values", help="Write generated values YAML")] = None,
    dry_run: Annotated[bool, typer.Option("--dry-run")] = False,
) -> None:
    """Build/push core, harness, and sandbox images and capture immutable @sha256 digests."""
    if provider != "gcp":
        _emit_non_gcp_plan(provider, "push", project, region, repo)
        return
    runner = ShellRunner(dry_run=dry_run)
    registry = _gcp_registry(project, region, repo)
    dockerfiles = {"core": "Dockerfile", "harness": "Dockerfile.harness", "sandbox": "Dockerfile.sandbox"}
    digests: dict[str, str] = {}
    try:
        runner.require_tools("docker", "gcloud")
        runner.run(["gcloud", "auth", "configure-docker", f"{region}-docker.pkg.dev", "--quiet"])
        for svc, df in dockerfiles.items():
            ref = f"{registry}/{svc}:{tag}"
            runner.run(["docker", "build", "-f", df, "-t", ref, "."])
            runner.run(["docker", "push", ref])
            if dry_run:
                digests[svc] = f"sha256:<{svc.upper()}_DIGEST>"
            else:
                res = runner.run(
                    ["gcloud", "artifacts", "docker", "images", "describe", ref, "--format=value(image_summary.digest)"],
                    capture=True,
                )
                digests[svc] = res.stdout.strip()
        if write_values is not None:
            doc = _build_values_doc(
                provider=provider,
                project=project,
                region=region,
                repo=repo,
                bucket=bucket or f"{project}-vernier-data",
                domain=domain,
                deployment_mode=deployment_mode,
                digests=digests,
            )
            rendered = format_yaml_block(doc)
            if dry_run:
                typer.echo(f"[dry-run] write {write_values}:\n{rendered}")
            else:
                write_values.write_text(rendered, encoding="utf-8")
                typer.echo(f"wrote {write_values}")
    except OpsCommandError as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(1) from exc


@cloud_app.command("values")
def cloud_values(
    provider: Annotated[CloudProviderName, typer.Option("--provider")] = "gcp",
    project: Annotated[str, typer.Option("--project")] = "my-vernier-prod",
    region: Annotated[str, typer.Option("--region")] = "us-central1",
    repo: Annotated[str, typer.Option("--repo")] = "vernier",
    bucket: Annotated[str | None, typer.Option("--bucket")] = None,
    domain: Annotated[str, typer.Option("--domain")] = "vernier.yourdomain.com",
    deployment_mode: Annotated[Literal["hosted", "self_hosted"], typer.Option("--deployment-mode")] = "hosted",
    out: Annotated[Path | None, typer.Option("--out", help="Write YAML to path (omit for stdout)")] = None,
    dry_run: Annotated[bool, typer.Option("--dry-run")] = False,
) -> None:
    """Generate a cloud Helm override values YAML (validated schema)."""
    rendered = format_yaml_block(
        _build_values_doc(
            provider=provider,
            project=project,
            region=region,
            repo=repo,
            bucket=bucket or f"{project}-vernier-data",
            domain=domain,
            deployment_mode=deployment_mode,
        )
    )
    if out is None or dry_run:
        typer.echo(rendered)
        return
    out.write_text(rendered, encoding="utf-8")
    typer.echo(f"wrote {out}")


@cloud_app.command("secrets")
def cloud_secrets(
    project: Annotated[str, typer.Option("--project")],
    provider: Annotated[CloudProviderName, typer.Option("--provider")] = "gcp",
    core_env: Annotated[Path | None, typer.Option("--core-env", help="Path to 0600 .env.core")] = None,
    harness_env: Annotated[Path | None, typer.Option("--harness-env", help="Path to 0600 .env.harness")] = None,
    generate_missing: Annotated[
        bool, typer.Option("--generate-missing", help="Generate Fernet/JWT/service keys in memory")
    ] = False,
    write_env: Annotated[
        Path | None, typer.Option("--write-env", help="Optionally write merged secrets to 0600 file")
    ] = None,
    dry_run: Annotated[bool, typer.Option("--dry-run")] = False,
) -> None:
    """Push secrets via stdin into GCP Secret Manager (never prints plaintext)."""
    if provider != "gcp":
        _emit_non_gcp_plan(provider, "secrets", project, "", "")
        return
    runner = ShellRunner(dry_run=dry_run)
    try:
        runner.require_tools("gcloud")
        merged: dict[str, str] = {}
        if core_env is not None:
            merged.update(parse_env_file(core_env))
        if harness_env is not None:
            for k, v in parse_env_file(harness_env).items():
                merged.setdefault(k, v)
        if generate_missing:
            for k, v in generate_crypto_secrets().items():
                merged.setdefault(k, v)
        for env_key, secret_name in _GCP_SECRET_MAP:
            val = merged.get(env_key)
            if not val:
                continue
            exists = runner.run(
                ["gcloud", "secrets", "describe", secret_name, f"--project={project}"],
                check=False,
                capture=True,
            )
            if runner.dry_run or exists.returncode != 0:
                runner.run(
                    ["gcloud", "secrets", "create", secret_name, f"--project={project}", "--data-file=-"],
                    input_bytes=val.encode("utf-8"),
                    redact_values=(val,),
                )
            else:
                runner.run(
                    ["gcloud", "secrets", "versions", "add", secret_name, f"--project={project}", "--data-file=-"],
                    input_bytes=val.encode("utf-8"),
                    redact_values=(val,),
                )
        if write_env is not None:
            content = "\n".join(f"{k}={v}" for k, v in merged.items()) + "\n"
            if dry_run:
                typer.echo(f"[dry-run] write {len(merged)} redacted key(s) to {write_env} (chmod 0600)")
            else:
                write_env.write_text(content, encoding="utf-8")
                if os.name == "posix":
                    os.chmod(write_env, 0o600)
                typer.echo(f"wrote {len(merged)} key(s) to {write_env} (0600)")
    except OpsCommandError as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(1) from exc


@cloud_app.command("deploy")
def cloud_deploy(
    provider: Annotated[CloudProviderName, typer.Option("--provider")] = "gcp",
    values: Annotated[Path, typer.Option("-f", "--values", help="Cloud override values YAML")] = Path(
        "values-gcp.yaml"
    ),
    base_values: Annotated[Path, typer.Option("--base-values")] = Path("charts/vernier/values-prod.yaml"),
    chart: Annotated[Path, typer.Option("--chart")] = Path("charts/vernier"),
    namespace: Annotated[str, typer.Option("--namespace", "-n")] = "vernier",
    release: Annotated[str, typer.Option("--release")] = "vernier",
    project: Annotated[str, typer.Option("--project")] = "",
    region: Annotated[str, typer.Option("--region")] = "us-central1",
    timeout: Annotated[str, typer.Option("--timeout")] = "8m",
    with_smoke: Annotated[bool, typer.Option("--with-smoke")] = False,
    base_url: Annotated[str, typer.Option("--base-url")] = "https://vernier.yourdomain.com",
    dry_run: Annotated[bool, typer.Option("--dry-run")] = False,
) -> None:
    """Deploy or safely upgrade Vernier on cloud Kubernetes via Helm v4 (`--rollback-on-failure`)."""
    if provider != "gcp" and not dry_run:
        _emit_non_gcp_plan(provider, "deploy", project, region, release)
        return
    runner = ShellRunner(dry_run=dry_run)
    try:
        runner.require_tools("helm")
        runner.run(
            [
                "helm", "upgrade", "--install", release, str(chart),
                "--namespace", namespace, "--create-namespace",
                "-f", str(base_values), "-f", str(values),
                "--rollback-on-failure", "--timeout", timeout,
            ]
        )
        if with_smoke:
            run_smoke_suite(
                runner,
                target="k8s",
                base_url=base_url,
                namespace=namespace,
                release=release,
                kubectl=_kubectl(),
                api_key=os.environ.get("OMNI_API_KEY"),
                admin_email=os.environ.get("SMOKE_ADMIN_EMAIL"),
                admin_password=os.environ.get("SMOKE_ADMIN_PASSWORD"),
            )
    except (OpsCommandError, RuntimeError) as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(1) from exc


@cloud_app.command("pause")
def cloud_pause(
    provider: Annotated[CloudProviderName, typer.Option("--provider")] = "gcp",
    namespace: Annotated[str, typer.Option("--namespace", "-n")] = "vernier",
    db_instance: Annotated[str | None, typer.Option("--db-instance", help="Stop Cloud SQL instance too")] = None,
    dry_run: Annotated[bool, typer.Option("--dry-run")] = False,
) -> None:
    """HPA-safe cost pause: lowers HPA minReplicas, scales Deployments to 0, stops Cloud SQL."""
    if provider != "gcp":
        _emit_non_gcp_plan(provider, "pause", "", "", "")
        return
    runner = ShellRunner(dry_run=dry_run)
    kubectl = _kubectl()
    try:
        runner.require_tools(kubectl, *(["gcloud"] if db_instance else ()))
        for hpa in ("vernier-harness", "vernier-sandbox"):
            runner.run(
                [kubectl, "-n", namespace, "patch", "hpa", hpa, "--type=merge", "-p", '{"spec":{"minReplicas":0}}'],
                check=False,
            )
        for deploy in ("vernier-core", "vernier-worker", "vernier-harness", "vernier-sandbox"):
            runner.run([kubectl, "-n", namespace, "scale", f"deploy/{deploy}", "--replicas=0"], check=False)
        if db_instance:
            runner.run(["gcloud", "sql", "instances", "patch", db_instance, "--activation-policy=NEVER", "--quiet"])
    except OpsCommandError as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(1) from exc


@cloud_app.command("resume")
def cloud_resume(
    provider: Annotated[CloudProviderName, typer.Option("--provider")] = "gcp",
    namespace: Annotated[str, typer.Option("--namespace", "-n")] = "vernier",
    db_instance: Annotated[str | None, typer.Option("--db-instance")] = None,
    replicas: Annotated[int, typer.Option("--replicas", min=1)] = 2,
    dry_run: Annotated[bool, typer.Option("--dry-run")] = False,
) -> None:
    """Resume paused cloud database and restore Deployment/HPA minimum replicas."""
    if provider != "gcp":
        _emit_non_gcp_plan(provider, "resume", "", "", "")
        return
    runner = ShellRunner(dry_run=dry_run)
    kubectl = _kubectl()
    try:
        runner.require_tools(kubectl, *(["gcloud"] if db_instance else ()))
        if db_instance:
            runner.run(["gcloud", "sql", "instances", "patch", db_instance, "--activation-policy=ALWAYS", "--quiet"])
        for deploy in ("vernier-core", "vernier-worker", "vernier-harness", "vernier-sandbox"):
            runner.run([kubectl, "-n", namespace, "scale", f"deploy/{deploy}", f"--replicas={replicas}"], check=False)
        for hpa in ("vernier-harness", "vernier-sandbox"):
            runner.run(
                [kubectl, "-n", namespace, "patch", "hpa", hpa, "--type=merge", "-p", f'{{"spec":{{"minReplicas":{replicas}}}}}'],
                check=False,
            )
    except OpsCommandError as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(1) from exc


@cloud_app.command("audit")
def cloud_audit(
    project: Annotated[str, typer.Option("--project")],
    provider: Annotated[CloudProviderName, typer.Option("--provider")] = "gcp",
    region: Annotated[str, typer.Option("--region")] = "us-central1",
    dry_run: Annotated[bool, typer.Option("--dry-run")] = False,
) -> None:
    """List remaining billable cloud resources (disks, static IPs, LBs, SQL, Redis, buckets)."""
    if provider != "gcp":
        _emit_non_gcp_plan(provider, "audit", project, region, "")
        return
    runner = ShellRunner(dry_run=dry_run)
    try:
        runner.require_tools("gcloud")
        for label, argv in (
            ("Clusters", ["gcloud", "container", "clusters", "list", f"--project={project}"]),
            ("Persistent Disks", ["gcloud", "compute", "disks", "list", f"--project={project}"]),
            ("Static IPs", ["gcloud", "compute", "addresses", "list", f"--project={project}"]),
            ("Forwarding Rules", ["gcloud", "compute", "forwarding-rules", "list", f"--project={project}"]),
            ("Cloud SQL", ["gcloud", "sql", "instances", "list", f"--project={project}"]),
            ("Memorystore Redis", ["gcloud", "redis", "instances", "list", f"--project={project}", f"--region={region}"]),
            ("Storage Buckets", ["gcloud", "storage", "buckets", "list", f"--project={project}"]),
            ("Artifact Registry", ["gcloud", "artifacts", "repositories", "list", f"--project={project}"]),
        ):
            safe_exec_echo(runner, label)
            runner.run(argv, check=False)
    except OpsCommandError as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(1) from exc


@cloud_app.command("uninstall")
def cloud_uninstall(
    namespace: Annotated[str, typer.Option("--namespace", "-n")] = "vernier",
    release: Annotated[str, typer.Option("--release")] = "vernier",
    addons: Annotated[bool, typer.Option("--addons", help="Also uninstall ingress-nginx and cert-manager")] = False,
    dry_run: Annotated[bool, typer.Option("--dry-run")] = False,
) -> None:
    """Uninstall Vernier Helm release (managed DB/Redis/buckets/secrets remain intact)."""
    runner = ShellRunner(dry_run=dry_run)
    try:
        runner.require_tools("helm")
        runner.run(["helm", "uninstall", release, "--namespace", namespace])
        if addons:
            runner.run(["helm", "uninstall", "ingress-nginx", "--namespace", "ingress-nginx"], check=False)
            runner.run(["helm", "uninstall", "cert-manager", "--namespace", "cert-manager"], check=False)
        typer.echo(
            "Helm does NOT delete: PVCs, Secrets, Namespace, Cloud SQL, Memorystore, GCS/S3 buckets, "
            "Artifact Registry, DNS records, or IAM bindings."
        )
    except OpsCommandError as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(1) from exc


@cloud_app.command("destroy")
def cloud_destroy(
    project: Annotated[str, typer.Option("--project")],
    provider: Annotated[CloudProviderName, typer.Option("--provider")] = "gcp",
    region: Annotated[str, typer.Option("--region")] = "us-central1",
    cluster: Annotated[str, typer.Option("--cluster")] = "vernier-gke",
    namespace: Annotated[str, typer.Option("--namespace", "-n")] = "vernier",
    release: Annotated[str, typer.Option("--release")] = "vernier",
    db_instance: Annotated[str | None, typer.Option("--db-instance")] = "vernier-pg",
    redis_instance: Annotated[str | None, typer.Option("--redis-instance")] = "vernier-redis",
    bucket: Annotated[str | None, typer.Option("--bucket")] = None,
    repo: Annotated[str | None, typer.Option("--repo")] = "vernier",
    disable_deletion_protection: Annotated[
        bool, typer.Option("--disable-deletion-protection", help="Clear Cloud SQL deletion protection")
    ] = False,
    delete_secrets: Annotated[bool, typer.Option("--delete-secrets")] = False,
    yes: Annotated[bool, typer.Option("-y", "--yes")] = False,
    dry_run: Annotated[bool, typer.Option("--dry-run")] = False,
) -> None:
    """DESTRUCTIVE: Ordered zero-billing teardown of Vernier cloud infrastructure + orphan audit."""
    if provider != "gcp":
        _emit_non_gcp_plan(provider, "destroy", project, region, cluster)
        return
    runner = ShellRunner(dry_run=dry_run)
    kubectl = _kubectl()
    bucket_name = bucket or f"{project}-vernier-data"
    items = [
        f"Helm releases: {release}, ingress-nginx, cert-manager",
        f"Namespace & PVCs: {namespace}",
        f"GKE cluster: {cluster} ({region})",
    ]
    if db_instance:
        items.append(f"Cloud SQL instance: {db_instance}")
    if redis_instance:
        items.append(f"Memorystore Redis: {redis_instance}")
    items.append(f"Versioned GCS bucket + ALL objects: gs://{bucket_name}")
    if repo:
        items.append(f"Artifact Registry repo: {repo}")
    if delete_secrets:
        items.append(f"GCP Secret Manager secrets ({len(_GCP_SECRET_MAP)} entries)")
    try:
        runner.require_tools("helm", kubectl, "gcloud")
        if not confirm_destructive(
            f"PERMANENTLY DESTROY Vernier cloud deployment in GCP project '{project}'?",
            items,
            assume_yes=yes,
            dry_run=dry_run,
        ):
            typer.echo("Aborted.")
            return
        runner.run(["helm", "uninstall", release, "-n", namespace], check=False)
        runner.run(["helm", "uninstall", "ingress-nginx", "-n", "ingress-nginx"], check=False)
        runner.run(["helm", "uninstall", "cert-manager", "-n", "cert-manager"], check=False)
        runner.run([kubectl, "-n", namespace, "delete", "pvc", "--all", "--ignore-not-found"], check=False)
        runner.run([kubectl, "delete", "namespace", namespace, "--ignore-not-found"], check=False)
        runner.run(["gcloud", "container", "clusters", "delete", cluster, f"--region={region}", "--quiet"], check=False)
        if db_instance:
            if disable_deletion_protection:
                runner.run(["gcloud", "sql", "instances", "patch", db_instance, "--no-deletion-protection", "--quiet"], check=False)
            runner.run(["gcloud", "sql", "instances", "delete", db_instance, "--quiet"], check=False)
        if redis_instance:
            runner.run(["gcloud", "redis", "instances", "delete", redis_instance, f"--region={region}", "--quiet"], check=False)
        runner.run(["gcloud", "storage", "rm", "--recursive", "--all-versions", f"gs://{bucket_name}/**"], check=False)
        runner.run(["gcloud", "storage", "buckets", "delete", f"gs://{bucket_name}", "--quiet"], check=False)
        if repo:
            runner.run(["gcloud", "artifacts", "repositories", "delete", repo, f"--location={region}", "--quiet"], check=False)
        if delete_secrets:
            for _env_key, secret_name in _GCP_SECRET_MAP:
                runner.run(["gcloud", "secrets", "delete", secret_name, f"--project={project}", "--quiet"], check=False)
        cloud_audit(provider="gcp", project=project, region=region, dry_run=dry_run)
    except OpsCommandError as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(1) from exc

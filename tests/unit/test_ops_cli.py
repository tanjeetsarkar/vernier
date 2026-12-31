"""Unit tests for the unified Python operations CLI (`vernier compose`, `k8s`, `cloud`)."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from omni_bi.cli import app
from omni_bi.ops.runner import (
    OpsCommandError,
    ShellRunner,
    confirm_destructive,
    generate_crypto_secrets,
    parse_env_file,
    redact_argv,
)

cli = CliRunner()


def test_redact_argv_masks_secrets_and_literals() -> None:
    cmd = [
        "kubectl",
        "-n",
        "vernier",
        "create",
        "secret",
        "generic",
        "s",
        "--from-literal=OMNI_BI_MASTER_KEY=super-secret-value",
        "--password=pw123",
    ]
    out = redact_argv(cmd, redact_values=("super-secret-value", "pw123"))
    assert "super-secret-value" not in out
    assert "pw123" not in out
    assert "<REDACTED>" in out


def test_generate_crypto_secrets_returns_strong_keys() -> None:
    sec = generate_crypto_secrets()
    assert len(sec["OMNI_BI_MASTER_KEY"]) >= 40
    assert len(sec["INTERNAL_JWT_SECRET"]) == 64
    assert len(sec["INTERNAL_SERVICE_TOKEN"]) == 64
    assert sec["INTERNAL_JWT_SECRET"] != sec["INTERNAL_SERVICE_TOKEN"]


def test_parse_env_file_handles_comments_quotes_and_exports(tmp_path: Path) -> None:
    env_file = tmp_path / ".env.core"
    env_file.write_text(
        "# comment\n"
        "export FOO='bar'\n"
        'BAZ="qux"\n'
        "PLAIN=abc=123\n",
        encoding="utf-8",
    )
    parsed = parse_env_file(env_file)
    assert parsed == {"FOO": "bar", "BAZ": "qux", "PLAIN": "abc=123"}


def test_confirm_destructive_blocks_non_tty_without_yes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    with pytest.raises(OpsCommandError, match="--yes"):
        confirm_destructive("wipe db", ["pg_data"], assume_yes=False, dry_run=False)
    assert confirm_destructive("wipe db", ["pg_data"], assume_yes=True, dry_run=False) is True
    assert confirm_destructive("wipe db", ["pg_data"], assume_yes=False, dry_run=True) is True


def test_shell_runner_dry_run_records_without_executing() -> None:
    runner = ShellRunner(dry_run=True)
    res = runner.run(["definitely-not-a-real-binary", "arg1"])
    assert res.dry_run is True
    assert res.returncode == 0
    assert runner.recorded == [("definitely-not-a-real-binary", "arg1")]


@pytest.mark.parametrize(
    "args",
    [
        ["compose", "up", "--profile", "search", "--with-smoke", "--dry-run"],
        ["compose", "stop", "--dry-run"],
        ["compose", "restart", "vernier-api", "--dry-run"],
        ["compose", "down", "--wipe-data", "--clean-images", "--drop-docling", "--dry-run"],
        ["compose", "status", "--dry-run"],
        ["compose", "logs", "vernier-api", "--tail", "20", "--dry-run"],
        ["compose", "backup", "--dry-run"],
        ["compose", "clean", "--drop-docling", "--prune-builder", "--dry-run"],
        ["compose", "smoke", "--dry-run"],
        ["k8s", "up", "--with-smoke", "--harness-replicas", "2", "--dry-run"],
        ["k8s", "resume", "--dry-run"],
        ["k8s", "pause", "--include-stateful", "--dry-run"],
        ["k8s", "stop-cluster", "--dry-run"],
        ["k8s", "secrets", "sync", "--dry-run"],
        ["k8s", "upgrade", "-f", "charts/vernier/values-prod.yaml", "--dry-run"],
        ["k8s", "rollback", "--dry-run"],
        ["k8s", "rollback", "2", "--dry-run"],
        ["k8s", "status", "--queues", "--logs", "--dry-run"],
        ["k8s", "queues", "--dry-run"],
        ["k8s", "logs", "harness", "--previous", "--dry-run"],
        ["k8s", "uninstall", "--dry-run"],
        ["k8s", "wipe", "--purge-namespace", "--dry-run"],
        ["k8s", "delete-cluster", "--clean-images", "--dry-run"],
        ["k8s", "smoke", "--dry-run"],
        ["cloud", "init", "--provider", "gcp", "--project", "p1", "--dry-run"],
        ["cloud", "init", "--provider", "eks", "--project", "p1", "--region", "us-east-1", "--dry-run"],
        ["cloud", "init", "--provider", "aks", "--project", "rg1", "--region", "eastus", "--dry-run"],
        ["cloud", "push", "--provider", "gcp", "--project", "p1", "--tag", "v2.1.0", "--write-values", "/tmp/vals.yaml", "--dry-run"],
        ["cloud", "values", "--provider", "gcp", "--project", "p1", "--dry-run"],
        ["cloud", "secrets", "--provider", "gcp", "--project", "p1", "--generate-missing", "--dry-run"],
        ["cloud", "deploy", "--provider", "gcp", "--values", "values-gcp.yaml", "--with-smoke", "--dry-run"],
        ["cloud", "pause", "--provider", "gcp", "--db-instance", "vernier-pg", "--dry-run"],
        ["cloud", "resume", "--provider", "gcp", "--db-instance", "vernier-pg", "--dry-run"],
        ["cloud", "audit", "--provider", "gcp", "--project", "p1", "--dry-run"],
        ["cloud", "uninstall", "--addons", "--dry-run"],
        ["cloud", "destroy", "--provider", "gcp", "--project", "p1", "--cluster", "c1", "--delete-secrets", "--disable-deletion-protection", "--dry-run"],
    ],
)
def test_ops_cli_commands_dry_run_exit_zero(args: list[str]) -> None:
    res = cli.invoke(app, args)
    assert res.exit_code == 0, f"{args} failed: {res.stdout} {res.stderr}"


def test_cloud_destroy_orders_teardown_and_audits() -> None:
    res = cli.invoke(
        app,
        [
            "cloud", "destroy", "--provider", "gcp",
            "--project", "my-proj", "--cluster", "vernier-gke",
            "--disable-deletion-protection", "--delete-secrets", "--dry-run",
        ],
    )
    assert res.exit_code == 0
    out = res.stdout
    idx_helm = out.index("helm uninstall vernier")
    idx_ns = out.index("kubectl delete namespace vernier")
    idx_gke = out.index("gcloud container clusters delete vernier-gke")
    idx_prot = out.index("--no-deletion-protection")
    idx_sql = out.index("gcloud sql instances delete vernier-pg")
    idx_bucket_empty = out.index("--all-versions")
    idx_bucket_del = out.index("gcloud storage buckets delete")
    idx_audit = out.index("Persistent Disks")
    assert idx_helm < idx_ns < idx_gke < idx_prot < idx_sql < idx_bucket_empty < idx_bucket_del < idx_audit


def test_k8s_secrets_sync_redacts_env_file_values(tmp_path: Path) -> None:
    core_env = tmp_path / ".env.core"
    secret_val = "ULTRA_SECRET_TOKEN_XYZ_987"
    core_env.write_text(f"OMNI_BI_MASTER_KEY={secret_val}\n", encoding="utf-8")
    res = cli.invoke(app, ["k8s", "secrets", "sync", "--core-env", str(core_env), "--dry-run"])
    assert res.exit_code == 0
    assert secret_val not in res.stdout
    assert "<REDACTED>" in res.stdout

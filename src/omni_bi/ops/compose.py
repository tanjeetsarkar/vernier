"""`vernier compose` — lifecycle, backup, smoke testing, and clean teardown for Docker Compose."""

from __future__ import annotations

import json
import os
import shutil
import socket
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
    safe_exec_echo,
)
from omni_bi.ops.smoke import run_smoke_suite

compose_app = typer.Typer(
    help="Manage the local Docker Compose stack (up, stop, down, backup, clean, smoke).",
    no_args_is_help=True,
)

COMPOSE_VOLUMES = ("pg_data", "redis_data", "minio_data", "vernier_data", "n8n_data")
DOCLING_IMAGE = "quay.io/docling-project/docling-serve:latest"


def _compose_base(compose_file: Path, profiles: list[str] | None) -> list[str]:
    argv = ["docker", "compose", "-f", str(compose_file)]
    for profile in profiles or ():
        argv.extend(["--profile", profile])
    return argv


def _port_open(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=1.0):
            return True
    except OSError:
        return False


def _wait_readyz(url: str, timeout_s: int, runner: ShellRunner) -> None:
    if runner.dry_run:
        typer.echo(f"[dry-run] wait for HTTP 200 at {url} (timeout={timeout_s}s)")
        return
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=4) as resp:
                if resp.status == 200:
                    typer.echo(f"PASS {url} returned HTTP 200")
                    return
        except (urllib.error.URLError, TimeoutError, OSError):
            pass
        time.sleep(2)
    typer.echo(f"WARN {url} did not return 200 within {timeout_s}s (inspect `vernier compose logs`)")


@compose_app.command("up")
def compose_up(
    file: Annotated[Path, typer.Option("-f", "--file", help="Compose file path")] = Path("compose.yaml"),
    profile: Annotated[
        list[str] | None, typer.Option("--profile", help="Optional profiles: search, docs, actions")
    ] = None,
    build: Annotated[bool, typer.Option("--build/--no-build", help="Rebuild images")] = True,
    wait: Annotated[bool, typer.Option("--wait/--no-wait", help="Wait for /readyz")] = True,
    wait_timeout: Annotated[int, typer.Option("--timeout", help="Readiness wait seconds")] = 180,
    with_smoke: Annotated[bool, typer.Option("--with-smoke", help="Run smoke suite after startup")] = False,
    base_url: Annotated[str, typer.Option("--base-url", help="External API/UI URL")] = "http://127.0.0.1:8000",
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Print commands without executing")] = False,
) -> None:
    """Start the local Docker Compose stack (with optional profiles and smoke test)."""
    runner = ShellRunner(dry_run=dry_run)
    try:
        runner.require_tools("docker")
        argv = [*_compose_base(file, profile), "up", "-d"]
        if build:
            argv.append("--build")
        safe_exec_echo(runner, "Starting Docker Compose stack")
        runner.run(argv)
        if wait:
            _wait_readyz(f"{base_url.rstrip('/')}/readyz", wait_timeout, runner)
        if with_smoke:
            run_smoke_suite(
                runner,
                target="compose",
                base_url=base_url,
                compose_file=str(file),
                api_key=os.environ.get("OMNI_API_KEY"),
                admin_email=os.environ.get("SMOKE_ADMIN_EMAIL"),
                admin_password=os.environ.get("SMOKE_ADMIN_PASSWORD"),
            )
        typer.echo(f"\nVernier Compose ready at {base_url} (stop: `vernier compose stop` | remove: `vernier compose down`)")
    except OpsCommandError as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(1) from exc


@compose_app.command("stop")
def compose_stop(
    file: Annotated[Path, typer.Option("-f", "--file", help="Compose file path")] = Path("compose.yaml"),
    profile: Annotated[
        list[str] | None, typer.Option("--profile", help="Optional profiles to include")
    ] = None,
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Print commands without executing")] = False,
) -> None:
    """Pause running Compose containers safely (keeps containers, networks, and all data)."""
    runner = ShellRunner(dry_run=dry_run)
    try:
        runner.require_tools("docker")
        runner.run([*_compose_base(file, profile), "stop"])
        typer.echo("Paused. Resume anytime with `docker compose start` or `vernier compose up --no-build`.")
    except OpsCommandError as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(1) from exc


@compose_app.command("restart")
def compose_restart(
    services: Annotated[list[str] | None, typer.Argument(help="Specific service(s) to restart")] = None,
    file: Annotated[Path, typer.Option("-f", "--file", help="Compose file path")] = Path("compose.yaml"),
    profile: Annotated[list[str] | None, typer.Option("--profile", help="Optional profiles")] = None,
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Print commands without executing")] = False,
) -> None:
    """Restart all or selected Compose services (picks up config/*.yaml edits)."""
    runner = ShellRunner(dry_run=dry_run)
    try:
        runner.require_tools("docker")
        runner.run([*_compose_base(file, profile), "restart", *(services or ())])
    except OpsCommandError as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(1) from exc


@compose_app.command("down")
def compose_down(
    file: Annotated[Path, typer.Option("-f", "--file", help="Compose file path")] = Path("compose.yaml"),
    profile: Annotated[
        list[str] | None, typer.Option("--profile", help="Optional profiles to stop/remove")
    ] = None,
    wipe_data: Annotated[
        bool, typer.Option("--wipe-data", help="DESTRUCTIVE: delete all Compose data volumes")
    ] = False,
    clean_images: Annotated[
        bool, typer.Option("--clean-images", help="Remove locally built Vernier Docker images")
    ] = False,
    drop_docling: Annotated[
        bool, typer.Option("--drop-docling", help="Also remove cached ~9.2 GB docling-serve image")
    ] = False,
    include_local_dir: Annotated[
        bool, typer.Option("--include-local-dir", help="With --wipe-data, also delete ./data")
    ] = False,
    yes: Annotated[bool, typer.Option("-y", "--yes", help="Skip confirmation prompt")] = False,
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Print commands without executing")] = False,
) -> None:
    """Stop & remove Compose containers (keeps volumes unless --wipe-data is set)."""
    runner = ShellRunner(dry_run=dry_run)
    try:
        runner.require_tools("docker")
        effective_profiles = profile or (["search", "docs", "actions"] if wipe_data else None)
        argv = [*_compose_base(file, effective_profiles), "down", "--remove-orphans"]
        if wipe_data:
            items = [f"named volume: {v}" for v in COMPOSE_VOLUMES]
            if include_local_dir:
                items.append("local directory: ./data")
            if clean_images:
                items.append("locally built images (--rmi local)")
            if drop_docling:
                items.append(f"cached image: {DOCLING_IMAGE}")
            if not confirm_destructive(
                "Stop Compose stack and PERMANENTLY DELETE all stored data volumes?",
                items,
                assume_yes=yes,
                dry_run=dry_run,
            ):
                typer.echo("Aborted.")
                return
            argv.append("-v")
        if clean_images:
            argv.extend(["--rmi", "local"])
        runner.run(argv)
        if drop_docling:
            runner.run(["docker", "image", "rm", "-f", DOCLING_IMAGE], check=False)
        if wipe_data and include_local_dir:
            data_dir = Path("data")
            if dry_run:
                typer.echo("[dry-run] rm -rf ./data")
            elif data_dir.exists():
                shutil.rmtree(data_dir)
                typer.echo("Removed ./data")
        if not wipe_data:
            typer.echo("Data volumes preserved. Re-run with `--wipe-data` only if you want to erase all data.")
    except OpsCommandError as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(1) from exc


@compose_app.command("status")
def compose_status(
    file: Annotated[Path, typer.Option("-f", "--file", help="Compose file path")] = Path("compose.yaml"),
    base_url: Annotated[str, typer.Option("--base-url", help="External API/UI URL")] = "http://127.0.0.1:8000",
    json_output: Annotated[bool, typer.Option("--json", help="Emit JSON summary")] = False,
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Print commands without executing")] = False,
) -> None:
    """Show Compose service state, volumes, port 8000 availability, and /readyz."""
    runner = ShellRunner(dry_run=dry_run)
    try:
        runner.require_tools("docker")
        ps = runner.run([*_compose_base(file, None), "ps"], capture=json_output)
        vols = runner.run(["docker", "volume", "ls", "--format", "{{.Name}}"], capture=True)
        vernier_vols = [v for v in vols.stdout.splitlines() if any(k in v for k in COMPOSE_VOLUMES)]
        readyz_ok = False
        readyz_body = ""
        if not dry_run:
            try:
                with urllib.request.urlopen(f"{base_url.rstrip('/')}/readyz", timeout=4) as resp:
                    readyz_ok = resp.status == 200
                    readyz_body = resp.read().decode("utf-8").strip()
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                readyz_body = str(exc)
        port_busy = _port_open("127.0.0.1", 8000) if not dry_run else False
        if json_output:
            typer.echo(
                json.dumps(
                    {
                        "readyz_ok": readyz_ok,
                        "readyz": readyz_body,
                        "port_8000_open": port_busy,
                        "volumes": vernier_vols,
                    },
                    indent=2,
                )
            )
            return
        if ps.stdout:
            typer.echo(ps.stdout)
        typer.echo(f"==> Port 8000 listening: {port_busy}")
        typer.echo(f"==> /readyz OK: {readyz_ok} ({readyz_body or 'dry-run'})")
        typer.echo(f"==> Matching volumes: {', '.join(vernier_vols) if vernier_vols else 'none'}")
    except OpsCommandError as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(1) from exc


@compose_app.command("logs")
def compose_logs(
    services: Annotated[list[str] | None, typer.Argument(help="Optional service name(s)")] = None,
    file: Annotated[Path, typer.Option("-f", "--file", help="Compose file path")] = Path("compose.yaml"),
    tail: Annotated[int, typer.Option("--tail", help="Number of lines")] = 60,
    follow: Annotated[bool, typer.Option("--follow", help="Stream logs continuously")] = False,
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Print commands without executing")] = False,
) -> None:
    """Tail logs for all or selected Compose services."""
    runner = ShellRunner(dry_run=dry_run)
    try:
        runner.require_tools("docker")
        argv = [*_compose_base(file, None), "logs", f"--tail={tail}"]
        if follow:
            argv.append("-f")
        argv.extend(services or ())
        runner.run(argv)
    except OpsCommandError as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(1) from exc


@compose_app.command("backup")
def compose_backup(
    out: Annotated[Path, typer.Option("--out", help="Host output directory")] = Path("backups"),
    file: Annotated[Path, typer.Option("-f", "--file", help="Compose file path")] = Path("compose.yaml"),
    skip_db: Annotated[bool, typer.Option("--skip-db", help="Skip pg_dump")] = False,
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Print commands without executing")] = False,
) -> None:
    """Back up local /data artifacts and PostgreSQL database out of Compose."""
    runner = ShellRunner(dry_run=dry_run)
    try:
        runner.require_tools("docker")
        if not dry_run:
            out.mkdir(parents=True, exist_ok=True)
        base = _compose_base(file, None)
        safe_exec_echo(runner, "Running omni-bi backup inside vernier-api")
        runner.run([*base, "exec", "-T", "vernier-api", "omni-bi", "backup", "--out", "/data/backups"])
        runner.run([*base, "cp", "vernier-api:/data/backups/.", str(out)])
        if not skip_db:
            dump_path = out / "postgres.sql"
            safe_exec_echo(runner, f"Dumping PostgreSQL database to {dump_path}")
            if dry_run:
                runner.run([*base, "exec", "-T", "postgres", "pg_dump", "-U", "vernier", "vernier"])
            else:
                res = runner.run(
                    [*base, "exec", "-T", "postgres", "pg_dump", "-U", "vernier", "vernier"],
                    capture=True,
                )
                dump_path.write_text(res.stdout, encoding="utf-8")
        typer.echo(f"Backup artifacts written under {out}")
    except OpsCommandError as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(1) from exc


@compose_app.command("clean")
def compose_clean(
    drop_docling: Annotated[
        bool, typer.Option("--drop-docling", help="Remove ~9.2 GB docling-serve image")
    ] = False,
    prune_builder: Annotated[
        bool, typer.Option("--prune-builder", help="Run `docker builder prune -f`")
    ] = False,
    yes: Annotated[bool, typer.Option("-y", "--yes", help="Skip confirmation prompt")] = False,
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Print commands without executing")] = False,
) -> None:
    """Reclaim Docker disk space from Vernier images/cache without touching unrelated volumes."""
    runner = ShellRunner(dry_run=dry_run)
    try:
        runner.require_tools("docker")
        items = ["local images: vernier/core:dev, vernier/harness:dev, vernier/sandbox:dev"]
        if drop_docling:
            items.append(f"cached image: {DOCLING_IMAGE}")
        if prune_builder:
            items.append("Docker build cache (`docker builder prune -f`)")
        if not confirm_destructive(
            "Reclaim local Docker images and build cache?",
            items,
            assume_yes=yes,
            dry_run=dry_run,
        ):
            typer.echo("Aborted.")
            return
        runner.run(
            ["docker", "image", "rm", "-f", "vernier/core:dev", "vernier/harness:dev", "vernier/sandbox:dev"],
            check=False,
        )
        if drop_docling:
            runner.run(["docker", "image", "rm", "-f", DOCLING_IMAGE], check=False)
        if prune_builder:
            runner.run(["docker", "builder", "prune", "-f"])
        typer.echo("Reclaim complete. Run `docker volume ls` to verify remaining named volumes.")
    except OpsCommandError as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(1) from exc


@compose_app.command("smoke")
def compose_smoke(
    file: Annotated[Path, typer.Option("-f", "--file", help="Compose file path")] = Path("compose.yaml"),
    base_url: Annotated[str, typer.Option("--base-url", help="External API/UI URL")] = "http://127.0.0.1:8000",
    api_key: Annotated[str | None, typer.Option("--api-key", envvar="OMNI_API_KEY")] = None,
    admin_email: Annotated[str | None, typer.Option("--admin-email", envvar="SMOKE_ADMIN_EMAIL")] = None,
    admin_password: Annotated[
        str | None, typer.Option("--admin-password", envvar="SMOKE_ADMIN_PASSWORD")
    ] = None,
    skip_phase5: Annotated[bool, typer.Option("--skip-phase5", help="Skip Phase 5 checks")] = False,
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Print commands without executing")] = False,
) -> None:
    """Run the full end-to-end smoke test suite against Docker Compose."""
    runner = ShellRunner(dry_run=dry_run)
    try:
        runner.require_tools("docker")
        run_smoke_suite(
            runner,
            target="compose",
            base_url=base_url,
            compose_file=str(file),
            api_key=api_key,
            admin_email=admin_email,
            admin_password=admin_password,
            skip_phase5=skip_phase5,
        )
    except (OpsCommandError, RuntimeError) as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(1) from exc

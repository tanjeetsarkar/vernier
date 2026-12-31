"""`omni-bi` command line: serve the app, inspect plugins, ingest sources, and export schemas."""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import shutil
import sqlite3
import stat
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Literal

import httpx
import typer
from pydantic import BaseModel

from omni_bi import __version__
from omni_bi.config import Settings, get_settings
from omni_bi.ops import cloud_app, compose_app, k8s_app

app = typer.Typer(
    help="Vernier (Omni-BI): workbench, Docker Compose, Kubernetes, and cloud operations CLI.",
    no_args_is_help=True,
)
app.add_typer(compose_app, name="compose")
app.add_typer(k8s_app, name="k8s")
app.add_typer(cloud_app, name="cloud")


@app.command()
def version() -> None:
    """Print the installed version."""
    typer.echo(f"omni-bi {__version__}")


class DoctorCheck(BaseModel):
    name: str
    status: Literal["pass", "warn", "fail"]
    message: str
    hint: str = ""


def _models_url(settings: Settings) -> str:
    base = (
        "https://openrouter.ai/api/v1"
        if settings.llm_provider == "openrouter"
        else settings.llm_base_url
    ).rstrip("/")
    return f"{base}/models"


async def _open_metadata_store(settings: Settings):
    """Open the configured metadata store (`postgres` default, or `sqlite` for offline tests)."""
    if settings.store_backend == "postgres":
        if settings.omni_database_url is None:
            raise ValueError("STORE_BACKEND=postgres requires OMNI_DATABASE_URL")
        from omni_bi.store.postgres_store import PostgresStore

        return await PostgresStore.create(
            settings.omni_database_url.get_secret_value(),
            embedding_dim=settings.embedding_dim,
            min_size=1,
            max_size=max(2, settings.pg_pool_min_size),
        )
    from omni_bi.store.sqlite_store import SQLiteStore

    settings.ensure_dirs()
    return SQLiteStore(settings.sqlite_path, embedding_dim=settings.embedding_dim)


async def _inspect_postgres_meta(dsn: str) -> tuple[int, str | None]:
    import asyncpg

    from omni_bi.store.postgres_base import normalize_asyncpg_dsn

    conn = await asyncpg.connect(normalize_asyncpg_dsn(dsn), timeout=5.0)
    try:
        ver_val = await conn.fetchval("SELECT value FROM meta WHERE key='schema_version'")
        hb_val = await conn.fetchval("SELECT value FROM meta WHERE key='worker_heartbeat'")
        return (int(ver_val) if ver_val is not None else 0, str(hb_val) if hb_val is not None else None)
    finally:
        await conn.close()


def _probe_url(url: str, *, headers: dict[str, str] | None = None, transport: httpx.BaseTransport | None = None) -> tuple[bool, str]:
    try:
        with httpx.Client(timeout=3.0, transport=transport, follow_redirects=False) as client:
            resp = client.get(url, headers=headers)
        if resp.status_code < 500:
            return True, f"HTTP {resp.status_code}"
        return False, f"HTTP {resp.status_code}"
    except httpx.HTTPError as exc:
        return False, str(exc)


def run_doctor_checks(
    settings: Settings,
    *,
    config_dir: Path | None = None,
    env_file: Path = Path(".env"),
    transport: httpx.BaseTransport | None = None,
) -> list[DoctorCheck]:
    """Run all 8 automated operational and security diagnostics."""
    from omni_bi.config_loader import find_legacy_env_keys, load_modular_config
    from omni_bi.security.secrets import SecretsCipher, SecretsError
    from omni_bi.store.sqlite_base import SCHEMA_VERSION

    checks: list[DoctorCheck] = []

    # 1. Config schema + legacy .env deprecation warnings
    try:
        modular = load_modular_config(config_dir)
        legacy = find_legacy_env_keys(env_file)
        if legacy:
            checks.append(
                DoctorCheck(
                    name="config_schema",
                    status="warn",
                    message=(
                        f"Validated {len(modular.loaded_files)} YAML file(s); "
                        f"{len(legacy)} legacy .env var(s) detected: {', '.join(legacy[:8])}"
                    ),
                    hint="Legacy .env overrides remain supported; migrate tunable knobs to config/*.yaml.",
                )
            )
        else:
            checks.append(
                DoctorCheck(
                    name="config_schema",
                    status="pass",
                    message=f"Validated {len(modular.loaded_files)} YAML file(s) with clean bootstrap .env",
                )
            )
    except ValueError as exc:
        checks.append(
            DoctorCheck(
                name="config_schema",
                status="fail",
                message=str(exc),
                hint="Fix the invalid YAML file or re-run `omni-bi init`.",
            )
        )

    # 2. Fernet master key validity
    try:
        cipher = SecretsCipher(settings.omni_bi_master_key)
        if cipher.configured:
            checks.append(
                DoctorCheck(
                    name="fernet_key",
                    status="pass",
                    message="OMNI_BI_MASTER_KEY is a valid Fernet key",
                )
            )
        else:
            checks.append(
                DoctorCheck(
                    name="fernet_key",
                    status="warn",
                    message="OMNI_BI_MASTER_KEY is not set",
                    hint="Run `omni-bi init` to generate a Fernet key for encrypted secrets.",
                )
            )
    except SecretsError as exc:
        checks.append(
            DoctorCheck(
                name="fernet_key",
                status="fail",
                message=str(exc),
                hint="Generate a valid key via `omni-bi init` or `Fernet.generate_key()`.",
            )
        )

    # 3. Database migration status & 4. Worker heartbeat
    heartbeat_raw: str | None = None
    if settings.store_backend == "postgres":
        if settings.omni_database_url is None:
            checks.append(
                DoctorCheck(
                    name="db_migrations",
                    status="fail",
                    message="STORE_BACKEND=postgres requires OMNI_DATABASE_URL",
                    hint="Set OMNI_DATABASE_URL (or run via Docker Compose / Kubernetes).",
                )
            )
        else:
            try:
                current_ver, heartbeat_raw = asyncio.run(
                    _inspect_postgres_meta(settings.omni_database_url.get_secret_value())
                )
                if current_ver == SCHEMA_VERSION:
                    checks.append(
                        DoctorCheck(
                            name="db_migrations",
                            status="pass",
                            message=f"PostgreSQL schema version is current (v{current_ver})",
                        )
                    )
                else:
                    checks.append(
                        DoctorCheck(
                            name="db_migrations",
                            status="fail",
                            message=f"PostgreSQL schema is v{current_ver}, expected v{SCHEMA_VERSION}",
                            hint="Run `alembic upgrade head` before serving traffic.",
                        )
                    )
            except Exception as exc:
                checks.append(
                    DoctorCheck(
                        name="db_migrations",
                        status="fail",
                        message=f"Could not inspect PostgreSQL database: {exc}",
                        hint="Verify PostgreSQL is reachable and `alembic upgrade head` has run.",
                    )
                )
    else:
        db_path = settings.sqlite_path
        if not db_path.is_file():
            checks.append(
                DoctorCheck(
                    name="db_migrations",
                    status="warn",
                    message=f"Database not initialized yet ({db_path})",
                    hint="Run `alembic upgrade head` or start `omni-bi serve` once.",
                )
            )
        else:
            try:
                with sqlite3.connect(f"file:{db_path.resolve()}?mode=ro", uri=True) as conn:
                    row = conn.execute(
                        "SELECT value FROM meta WHERE key='schema_version'"
                    ).fetchone()
                    hb_row = conn.execute(
                        "SELECT value FROM meta WHERE key='worker_heartbeat'"
                    ).fetchone()
                    heartbeat_raw = str(hb_row[0]) if hb_row is not None else None
                current_ver = int(row[0]) if row is not None else 0
                if current_ver == SCHEMA_VERSION:
                    checks.append(
                        DoctorCheck(
                            name="db_migrations",
                            status="pass",
                            message=f"SQLite schema version is current (v{current_ver})",
                        )
                    )
                else:
                    checks.append(
                        DoctorCheck(
                            name="db_migrations",
                            status="fail",
                            message=f"SQLite schema is v{current_ver}, expected v{SCHEMA_VERSION}",
                            hint="Run `alembic upgrade head` before serving traffic.",
                        )
                    )
            except (sqlite3.Error, ValueError) as exc:
                checks.append(
                    DoctorCheck(
                        name="db_migrations",
                        status="fail",
                        message=f"Could not inspect SQLite database: {exc}",
                        hint="Verify database file permissions and integrity.",
                    )
                )

    hb_status: Literal["pass", "warn", "fail"] = "fail" if settings.omni_readyz_require_worker else "warn"
    if heartbeat_raw is None:
        checks.append(
            DoctorCheck(
                name="worker_heartbeat",
                status=hb_status,
                message="No worker heartbeat recorded",
                hint="Start `omni-bi worker` if running background pipelines/watches.",
            )
        )
    else:
        try:
            age_s = (datetime.now(UTC) - datetime.fromisoformat(heartbeat_raw)).total_seconds()
            if age_s <= settings.worker_heartbeat_ttl_seconds:
                checks.append(
                    DoctorCheck(
                        name="worker_heartbeat",
                        status="pass",
                        message=f"Worker heartbeat fresh ({age_s:.1f}s ago)",
                    )
                )
            else:
                checks.append(
                    DoctorCheck(
                        name="worker_heartbeat",
                        status=hb_status,
                        message=(
                            f"Worker heartbeat stale ({age_s:.1f}s ago > "
                            f"{settings.worker_heartbeat_ttl_seconds}s TTL)"
                        ),
                        hint="Check `vernier-worker` logs and restart the worker.",
                    )
                )
        except ValueError as exc:
            checks.append(
                DoctorCheck(
                    name="worker_heartbeat",
                    status=hb_status,
                    message=f"Invalid worker heartbeat timestamp: {exc}",
                )
            )

    # 5. LLM reachability
    if settings.llm_provider == "mock":
        checks.append(
            DoctorCheck(
                name="llm_reachability",
                status="pass",
                message="Mock LLM mode active (network probe skipped)",
            )
        )
    else:
        headers = (
            {"Authorization": f"Bearer {settings.llm_api_key}"} if settings.llm_api_key else None
        )
        ok, detail = _probe_url(_models_url(settings), headers=headers, transport=transport)
        checks.append(
            DoctorCheck(
                name="llm_reachability",
                status="pass" if ok else "warn",
                message=(
                    f"LLM endpoint reachable ({detail})"
                    if ok
                    else f"LLM endpoint unreachable: {detail}"
                ),
                hint="" if ok else f"Verify LLM_BASE_URL ({settings.llm_base_url}) is running.",
            )
        )

    # 6. SearXNG / Docling health
    service_issues: list[str] = []
    if settings.web_search_provider == "searxng" and settings.web_search_url:
        ok, detail = _probe_url(settings.web_search_url, transport=transport)
        if not ok:
            service_issues.append(f"SearXNG ({detail})")
    if settings.docling_url:
        docling_probe = f"{settings.docling_url.rstrip('/')}/health"
        ok, detail = _probe_url(docling_probe, transport=transport)
        if not ok:
            service_issues.append(f"Docling ({detail})")
    if service_issues:
        checks.append(
            DoctorCheck(
                name="search_and_docling",
                status="warn",
                message=f"Optional service unreachable: {', '.join(service_issues)}",
                hint="Start the corresponding Compose profile or unset the service URL.",
            )
        )
    else:
        checks.append(
            DoctorCheck(
                name="search_and_docling",
                status="pass",
                message="Configured optional search/document services healthy (or disabled)",
            )
        )

    # 7. Disk space
    probe_dir = settings.omni_data_dir.resolve()
    while not probe_dir.exists() and probe_dir != probe_dir.parent:
        probe_dir = probe_dir.parent
    usage = shutil.disk_usage(probe_dir)
    free_mb = usage.free / (1024 * 1024)
    if free_mb >= 1024:
        checks.append(
            DoctorCheck(
                name="disk_space",
                status="pass",
                message=f"{free_mb / 1024:.1f} GiB free at {probe_dir}",
            )
        )
    elif free_mb >= 200:
        checks.append(
            DoctorCheck(
                name="disk_space",
                status="warn",
                message=f"Low disk space: {free_mb:.0f} MiB free at {probe_dir}",
                hint="Free disk space before running large ingestions or backups.",
            )
        )
    else:
        checks.append(
            DoctorCheck(
                name="disk_space",
                status="fail",
                message=f"Critically low disk space: {free_mb:.0f} MiB free at {probe_dir}",
                hint="At least 200 MiB free is required.",
            )
        )

    # 8. Security posture
    warnings: list[str] = []
    public_bind = settings.omni_host in ("0.0.0.0", "::")
    if public_bind and not settings.omni_auth_required:
        warnings.append("auth_required=false while bound to non-loopback host")
    if public_bind and settings.omni_bi_auth_mode == "local" and not settings.omni_admin_password_hash:
        warnings.append("local mode has no OMNI_ADMIN_PASSWORD_HASH on non-loopback bind")
    if settings.web_search_allow_private_hosts:
        warnings.append("web_search_allow_private_hosts=true (confirm trusted network only)")
    if os.name == "posix" and env_file.is_file():
        mode = stat.S_IMODE(env_file.stat().st_mode)
        if mode & 0o077:
            warnings.append(f"{env_file} permissions are {oct(mode)} (recommend 0o600)")
    if warnings:
        checks.append(
            DoctorCheck(
                name="security_posture",
                status="warn",
                message="; ".join(warnings),
                hint="Enable OMNI_AUTH_REQUIRED=true, set an admin password, and chmod 600 .env.",
            )
        )
    else:
        checks.append(
            DoctorCheck(
                name="security_posture",
                status="pass",
                message="Security defaults look healthy",
            )
        )

    return checks


@app.command()
def init(
    target_dir: Annotated[
        Path, typer.Option("--dir", help="Directory where .env and config/ will be written")
    ] = Path("."),
    auth_mode: Annotated[
        str | None, typer.Option("--auth-mode", help="local | forward_auth | oidc")
    ] = None,
    admin_password: Annotated[
        str | None, typer.Option("--admin-password", help="Admin password (hashed with Argon2)")
    ] = None,
    llm_base_url: Annotated[
        str | None, typer.Option("--llm-base-url", help="OpenAI-compatible LLM base URL")
    ] = None,
    llm_api_key: Annotated[
        str | None, typer.Option("--llm-api-key", help="LLM API key")
    ] = None,
    llm_model: Annotated[
        str | None, typer.Option("--llm-model", help="Primary LLM model name")
    ] = None,
    web_search: Annotated[
        str | None, typer.Option("--web-search", help="none | searxng | tavily | exa")
    ] = None,
    non_interactive: Annotated[
        bool, typer.Option("--non-interactive", help="Use flags/defaults without prompting")
    ] = False,
    force: Annotated[
        bool, typer.Option("--force", help="Overwrite existing .env and config/*.yaml files")
    ] = False,
) -> None:
    """Initialize a minimal bootstrap `.env` and starter `config/*.yaml` files."""
    from omni_bi.config_loader import render_starter_configs
    from omni_bi.harness.prompts import SYSTEM_PROMPT
    from omni_bi.security.auth import hash_password
    from omni_bi.security.secrets import generate_master_key

    env_path = target_dir / ".env"
    if env_path.exists() and not force:
        typer.echo(f"refusing to overwrite existing {env_path} (pass --force to overwrite)", err=True)
        raise typer.Exit(1)

    if non_interactive:
        chosen_auth = (auth_mode or "local").strip().lower()
        chosen_pw = admin_password or ""
        chosen_url = (llm_base_url or "http://localhost:11434/v1").strip()
        chosen_key = (llm_api_key or "ollama").strip()
        chosen_model = (llm_model or "qwen2.5:3b").strip()
        chosen_search = (web_search or "none").strip().lower()
    else:
        chosen_auth = (
            auth_mode
            or typer.prompt("Auth mode (local | forward_auth | oidc)", default="local")
        ).strip().lower()
        if admin_password is not None:
            chosen_pw = admin_password
        elif chosen_auth == "local":
            chosen_pw = typer.prompt(
                "Admin password (leave blank for open localhost mode)",
                default="",
                hide_input=True,
                confirmation_prompt=True,
                show_default=False,
            )
        else:
            chosen_pw = ""
        chosen_url = (
            llm_base_url
            or typer.prompt("LLM base URL", default="http://localhost:11434/v1")
        ).strip()
        chosen_key = (llm_api_key or typer.prompt("LLM API key", default="ollama")).strip()
        chosen_model = (llm_model or typer.prompt("Primary LLM model", default="qwen2.5:3b")).strip()
        chosen_search = (
            web_search
            or typer.prompt("Web search provider (none | searxng | tavily | exa)", default="none")
        ).strip().lower()

    if chosen_auth not in ("local", "forward_auth", "oidc"):
        typer.echo(f"invalid auth mode: {chosen_auth!r}", err=True)
        raise typer.Exit(1)
    if chosen_search not in ("none", "searxng", "tavily", "exa"):
        typer.echo(f"invalid web search provider: {chosen_search!r}", err=True)
        raise typer.Exit(1)

    target_dir.mkdir(parents=True, exist_ok=True)
    master_key = generate_master_key()
    session_secret = secrets.token_urlsafe(32)
    env_lines = [
        "# Vernier v1.2 minimal bootstrap environment (generated by `omni-bi init`)",
        f"OMNI_AUTH_MODE={chosen_auth}",
        f"OMNI_BI_MASTER_KEY={master_key}",
        f"LLM_BASE_URL={chosen_url}",
        f"LLM_API_KEY={chosen_key}",
        f"LLM_MODEL={chosen_model}",
        f"OMNI_SESSION_SECRET={session_secret}",
    ]
    if chosen_pw:
        env_lines.append(f"OMNI_ADMIN_PASSWORD_HASH={hash_password(chosen_pw)}")
    if chosen_search != "none":
        env_lines.append(f"WEB_SEARCH_PROVIDER={chosen_search}")
    env_path.write_text("\n".join(env_lines) + "\n", encoding="utf-8")
    if os.name == "posix":
        os.chmod(env_path, 0o600)

    config_root = target_dir / "config"
    configs = render_starter_configs(
        auth_required=bool(chosen_pw),
        llm_primary=chosen_model,
        llm_fast=chosen_model,
        planner_template=SYSTEM_PROMPT,
    )
    written_configs: list[Path] = []
    skipped_configs: list[Path] = []
    for rel, content in configs.items():
        dest = config_root / rel
        if dest.exists() and not force:
            skipped_configs.append(dest)
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content, encoding="utf-8")
        written_configs.append(dest)

    typer.echo(f"wrote {env_path}")
    for path in written_configs:
        typer.echo(f"wrote {path}")
    for path in skipped_configs:
        typer.echo(f"kept existing {path}")
    typer.echo("Next steps: run `omni-bi doctor`, then `omni-bi serve` and `omni-bi worker`.")


@app.command()
def doctor(
    config_dir: Annotated[
        Path | None, typer.Option("--config-dir", help="Path to config/ directory")
    ] = None,
    env_file: Annotated[
        Path, typer.Option("--env-file", help="Path to .env file to audit")
    ] = Path(".env"),
    json_output: Annotated[
        bool, typer.Option("--json", help="Emit JSON check results")
    ] = False,
) -> None:
    """Run 8 automated health, config, migration, and security checks."""
    from omni_bi.config_loader import defer_yaml_errors

    try:
        settings = get_settings()
    except ValueError:
        with defer_yaml_errors():
            settings = get_settings()
    checks = run_doctor_checks(settings, config_dir=config_dir, env_file=env_file)
    if json_output:
        typer.echo(json.dumps([c.model_dump() for c in checks], indent=2))
    else:
        for check in checks:
            tag = f"[{check.status.upper()}]"
            typer.echo(f"{tag:<6} {check.name:<18} {check.message}")
            if check.hint and check.status != "pass":
                typer.echo(f"       hint: {check.hint}")
    if any(c.status == "fail" for c in checks):
        raise typer.Exit(1)


@app.command()
def serve(
    host: Annotated[str | None, typer.Option(help="Bind host (default OMNI_HOST)")] = None,
    port: Annotated[int | None, typer.Option(help="Bind port (default OMNI_PORT)")] = None,
) -> None:
    """Run the API and the built web workbench on one port."""
    import uvicorn

    from omni_bi.api.app import create_app

    settings = get_settings()
    uvicorn.run(
        create_app(settings), host=host or settings.omni_host, port=port or settings.omni_port
    )


@app.command()
def worker(
    poll_interval: Annotated[
        float | None, typer.Option(help="Queue poll interval in seconds")
    ] = None,
    heartbeat_interval: Annotated[
        float | None, typer.Option(help="Heartbeat interval in seconds")
    ] = None,
    drain_timeout: Annotated[
        float | None, typer.Option(help="Graceful shutdown drain timeout in seconds")
    ] = None,
) -> None:
    """Run the isolated background job worker loop."""
    import logging

    from omni_bi.worker import (
        JobQueue,
        PostgresJobQueue,
        SQLiteJobQueue,
        WorkerRunner,
        build_pipeline_tasks,
    )

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    settings = get_settings()
    settings.ensure_dirs()

    async def _run() -> None:
        store = await _open_metadata_store(settings)
        queue: JobQueue
        if settings.store_backend == "postgres":
            from omni_bi.store.postgres_store import PostgresStore

            assert isinstance(store, PostgresStore)
            queue = PostgresJobQueue(store.pool, owns_pool=False)
        else:
            queue = SQLiteJobQueue(settings.sqlite_path)
        runner = WorkerRunner(
            queue=queue,
            store=store,
            tasks=build_pipeline_tasks(settings),
            poll_interval=poll_interval
            if poll_interval is not None
            else settings.worker_poll_interval_seconds,
            heartbeat_interval=heartbeat_interval
            if heartbeat_interval is not None
            else settings.worker_heartbeat_interval_seconds,
            drain_timeout=drain_timeout
            if drain_timeout is not None
            else settings.worker_drain_timeout_seconds,
        )
        runner.install_signal_handlers()
        batch_stop = asyncio.Event()
        batch_task: asyncio.Task[None] | None = None
        batch_services = None
        batch_redis = None
        if settings.bus_backend == "redis" and settings.redis_url is not None:
            import redis.asyncio as aioredis

            from omni_bi.services import build_services
            from omni_bi.worker.batch_consumer import run_core_batch_loop

            batch_services = await build_services(settings)
            batch_redis = aioredis.from_url(settings.redis_url.get_secret_value())
            batch_task = asyncio.create_task(
                run_core_batch_loop(
                    services=batch_services,
                    redis_client=batch_redis,
                    consumer_name=runner.worker_id,
                    stop_event=batch_stop,
                ),
                name=f"core-batch-consumer:{runner.worker_id}",
            )
        try:
            await runner.run()
        finally:
            batch_stop.set()
            if batch_task is not None:
                try:
                    await asyncio.wait_for(batch_task, timeout=15.0)
                except TimeoutError:
                    batch_task.cancel()
                    await asyncio.gather(batch_task, return_exceptions=True)
            if batch_redis is not None:
                await batch_redis.aclose()
            if batch_services is not None:
                await batch_services.close()
            await queue.close()
            await store.close()

    asyncio.run(_run())


@app.command()
def plugins() -> None:
    """List discovered plugins with their category and availability."""
    from omni_bi.plugins.registry import PluginRegistry

    registry = PluginRegistry.discover(get_settings())
    for info in registry.describe():
        state = "available" if info.available else f"unavailable ({info.unavailable_reason})"
        approval = " [requires approval]" if info.requires_approval else ""
        typer.echo(f"{info.category:<11} {info.name:<16} {state}{approval}\n    {info.description}")


@app.command()
def ingest(
    plugin: Annotated[str, typer.Argument(help="Ingestor name, e.g. local_dataset, rss_news")],
    params: Annotated[str, typer.Option(help='JSON params, e.g. \'{"path": "sales.csv"}\'')] = "{}",
) -> None:
    """Run an ingestor from the command line (local paths are allowed here)."""
    from omni_bi.services import build_services

    async def _run() -> None:
        services = await build_services(get_settings())
        try:
            result = await services.ingest(plugin, json.loads(params))
            typer.echo(
                result.model_dump_json(indent=2, exclude={"documents": {"__all__": {"content_md"}}})
            )
        finally:
            await services.close()

    asyncio.run(_run())


@app.command()
def schema(
    out: Annotated[Path, typer.Option(help="Write OpenAPI JSON here")] = Path("openapi.json"),
) -> None:
    """Export the OpenAPI document (request/response schemas are generated from the models)."""
    from omni_bi.api.app import create_app

    out.write_text(json.dumps(create_app(get_settings()).openapi(), indent=2))
    typer.echo(f"wrote {out}")


@app.command()
def backup(
    out: Annotated[Path, typer.Option("--out", help="Directory to write the .tar.zst backup")],
) -> None:
    """Create an atomic `.tar.zst` backup of local data artifacts (use `pg_dump` / PITR for PostgreSQL)."""
    from omni_bi.backup import create_backup
    from omni_bi.security.audit import record_audit_event

    settings = get_settings()
    archive = create_backup(settings.data_dir, out)
    if settings.store_backend == "postgres" or settings.sqlite_path.is_file():
        async def _audit() -> None:
            store = await _open_metadata_store(settings)
            try:
                await record_audit_event(
                    store,
                    action="backup.created",
                    actor_id="cli",
                    actor_role="admin",
                    target_type="backup",
                    target_id=archive.name,
                    details={"archive": archive.name, "store_backend": settings.store_backend},
                )
            finally:
                await store.close()

        asyncio.run(_audit())
    typer.echo(f"wrote {archive}")
    if settings.store_backend == "postgres":
        typer.echo(
            "note: STORE_BACKEND=postgres — back up PostgreSQL separately with `pg_dump` "
            "or managed PITR snapshots, and version your S3/MinIO bucket."
        )


@app.command()
def restore(
    archive: Annotated[Path, typer.Option("--in", help="Path to a .tar.zst backup archive")],
    target: Annotated[
        Path | None, typer.Option("--target", help="Restore target directory (default OMNI_DATA_DIR)")
    ] = None,
    force: Annotated[
        bool, typer.Option("--force", help="Allow restoring into a non-empty directory")
    ] = False,
) -> None:
    """Verify SHA-256 manifest and restore a `.tar.zst` backup archive."""
    from omni_bi.backup import restore_backup

    dest = target or get_settings().data_dir
    try:
        manifest = restore_backup(archive, dest, force=force)
    except (FileNotFoundError, FileExistsError, ValueError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc
    typer.echo(f"restored {len(manifest.files)} file(s) to {dest}")


semantic_app = typer.Typer(
    help="Sync the semantic layer (metrics, glossary, endorsed queries) with a YAML file.",
    no_args_is_help=True,
)
app.add_typer(semantic_app, name="semantic")


@semantic_app.command("import")
def semantic_import(
    path: Annotated[Path, typer.Argument(help="YAML file to read", exists=True, dir_okay=False)],
) -> None:
    """Upsert semantic entries from YAML (matched by name)."""
    from omni_bi.semantic import import_entries, parse_yaml
    from omni_bi.services import build_services

    try:
        entries = parse_yaml(path.read_text())
    except ValueError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc

    async def _run() -> tuple[int, int]:
        services = await build_services(get_settings())
        try:
            return await import_entries(services.store, entries)
        finally:
            await services.close()

    created, updated = asyncio.run(_run())
    typer.echo(f"imported {path}: {created} created, {updated} updated")


@semantic_app.command("export")
def semantic_export(
    path: Annotated[Path, typer.Argument(help="YAML file to write", dir_okay=False)],
) -> None:
    """Write every semantic entry to YAML, sorted by name."""
    from omni_bi.semantic import dump_yaml
    from omni_bi.services import build_services

    async def _run() -> str:
        services = await build_services(get_settings())
        try:
            return dump_yaml(await services.store.list_semantic_entries())
        finally:
            await services.close()

    path.write_text(asyncio.run(_run()))
    typer.echo(f"wrote {path}")


_VALID_ROLES = ("viewer", "analyst", "approver", "admin")


def _validate_role(role: str) -> str:
    normalized = role.strip().lower()
    if normalized not in _VALID_ROLES:
        typer.echo(f"invalid role {role!r}; expected one of: {', '.join(_VALID_ROLES)}", err=True)
        raise typer.Exit(1)
    return normalized


admin_app = typer.Typer(
    help="Manage local users, roles, project token budgets, and audit logs.",
    no_args_is_help=True,
)
app.add_typer(admin_app, name="admin")


@admin_app.command("create-user")
def admin_create_user(
    email: Annotated[str, typer.Option("--email", help="User email address")],
    role: Annotated[str, typer.Option("--role", help="Role: viewer | analyst | approver | admin")],
    password: Annotated[
        str | None,
        typer.Option(
            "--password",
            help="Password (avoid in shared shells; prefer interactive prompt or --password-stdin)",
        ),
    ] = None,
    password_stdin: Annotated[
        bool,
        typer.Option("--password-stdin", help="Read password from stdin"),
    ] = False,
) -> None:
    """Create a local user account with an Argon2id password hash and log an audit event."""
    import sys

    from omni_bi.security.audit import record_audit_event
    from omni_bi.security.auth import hash_password

    chosen_role = _validate_role(role)
    if password is not None and password_stdin:
        typer.echo("pass either --password or --password-stdin, not both", err=True)
        raise typer.Exit(1)
    if password_stdin:
        raw_password = sys.stdin.read().rstrip("\r\n")
    elif password is not None:
        raw_password = password
    else:
        raw_password = typer.prompt("Password", hide_input=True, confirmation_prompt=True)
    if not raw_password:
        typer.echo("password cannot be empty", err=True)
        raise typer.Exit(1)

    pw_hash = hash_password(raw_password)
    settings = get_settings()
    settings.ensure_dirs()

    async def _run() -> dict[str, object]:
        store = await _open_metadata_store(settings)
        try:
            user = await store.create_local_user(email, pw_hash, chosen_role)
            await record_audit_event(
                store,
                action="user.role_changed",
                actor_id="cli",
                actor_role="admin",
                target_type="user",
                target_id=str(user["user_id"]),
                details={"email": user["email"], "role": chosen_role, "op": "create"},
            )
            return user
        finally:
            await store.close()

    try:
        user = asyncio.run(_run())
    except ValueError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc
    typer.echo(f"created user {user['email']} ({user['user_id']}) with role={user['role']}")


@admin_app.command("set-role")
def admin_set_role(
    email: Annotated[str, typer.Option("--email", help="User email address")],
    role: Annotated[str, typer.Option("--role", help="Role: viewer | analyst | approver | admin")],
) -> None:
    """Update a local user's role and record an audit event."""
    from omni_bi.security.audit import record_audit_event

    chosen_role = _validate_role(role)
    settings = get_settings()
    settings.ensure_dirs()

    async def _run() -> dict[str, object] | None:
        store = await _open_metadata_store(settings)
        try:
            updated = await store.set_local_user_role(email, chosen_role)
            if updated is not None:
                await record_audit_event(
                    store,
                    action="user.role_changed",
                    actor_id="cli",
                    actor_role="admin",
                    target_type="user",
                    target_id=str(updated["user_id"]),
                    details={"email": updated["email"], "role": chosen_role, "op": "set_role"},
                )
            return updated
        finally:
            await store.close()

    updated = asyncio.run(_run())
    if updated is None:
        typer.echo(f"user {email!r} not found", err=True)
        raise typer.Exit(1)
    typer.echo(f"updated {updated['email']} role={updated['role']}")


@admin_app.command("set-budget")
def admin_set_budget(
    project: Annotated[str, typer.Option("--project", help="Project ID (e.g. prj_default)")],
    tokens: Annotated[
        int, typer.Option("--tokens", min=0, help="Monthly LLM token cap (0 = unlimited)")
    ],
) -> None:
    """Set a project's hard monthly LLM token cap and record an audit event."""
    from omni_bi.security.audit import record_audit_event

    settings = get_settings()
    settings.ensure_dirs()

    async def _run() -> bool:
        store = await _open_metadata_store(settings)
        try:
            ok = await store.set_project_monthly_budget(project, tokens)
            if ok:
                await record_audit_event(
                    store,
                    action="config.updated",
                    actor_id="cli",
                    actor_role="admin",
                    target_type="project_budget",
                    target_id=project,
                    project_id=project,
                    details={"monthly_token_budget": tokens},
                )
            return ok
        finally:
            await store.close()

    if not asyncio.run(_run()):
        typer.echo(f"project {project!r} not found", err=True)
        raise typer.Exit(1)
    label = "unlimited" if tokens == 0 else f"{tokens:,} tokens/month"
    typer.echo(f"set budget for {project}: {label}")


@admin_app.command("export-audit")
def admin_export_audit(
    out: Annotated[Path, typer.Option("--out", help="Output file path (e.g. audit.jsonl)")],
    fmt: Annotated[
        Literal["jsonl", "csv"], typer.Option("--format", help="Output format: jsonl or csv")
    ] = "jsonl",
    limit: Annotated[
        int, typer.Option("--limit", min=1, max=1000, help="Maximum audit events to export")
    ] = 1000,
) -> None:
    """Export append-only security and governance audit events."""
    from omni_bi.security.audit import AuditEvent, format_audit_csv, format_audit_jsonl

    settings = get_settings()
    settings.ensure_dirs()

    async def _run() -> list[AuditEvent]:
        store = await _open_metadata_store(settings)
        try:
            return await store.list_audit_events(limit=limit)
        finally:
            await store.close()

    events = asyncio.run(_run())
    out.parent.mkdir(parents=True, exist_ok=True)
    rendered = format_audit_csv(events) if fmt == "csv" else format_audit_jsonl(events)
    out.write_text(rendered, encoding="utf-8")
    typer.echo(f"exported {len(events)} audit event(s) to {out}")


if __name__ == "__main__":
    app()

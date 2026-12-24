"""`omni-bi` command line: serve the app, inspect plugins, ingest sources, and export schemas."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Annotated

import typer

from omni_bi import __version__
from omni_bi.config import get_settings

app = typer.Typer(help="Omni-BI: local-first hybrid business intelligence.", no_args_is_help=True)


@app.command()
def version() -> None:
    """Print the installed version."""
    typer.echo(f"omni-bi {__version__}")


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

    from omni_bi.store.sqlite_store import SQLiteStore
    from omni_bi.worker import SQLiteJobQueue, WorkerRunner, build_pipeline_tasks

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    settings = get_settings()
    settings.ensure_dirs()

    async def _run() -> None:
        store = SQLiteStore(settings.sqlite_path, embedding_dim=settings.embedding_dim)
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
        try:
            await runner.run()
        finally:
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
    """Create an atomic `.tar.zst` backup (SQLite online backup + Silver Parquet + Bronze blobs)."""
    from omni_bi.backup import create_backup

    archive = create_backup(get_settings().data_dir, out)
    typer.echo(f"wrote {archive}")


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


if __name__ == "__main__":
    app()

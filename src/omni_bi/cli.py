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


if __name__ == "__main__":
    app()

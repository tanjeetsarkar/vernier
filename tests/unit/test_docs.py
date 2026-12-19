"""Self-documentation checks: docs must stay in sync with the code they describe."""

import re
from pathlib import Path
from typing import get_args

import pytest
from fastapi.routing import APIRoute

from omni_bi.api.app import create_app
from omni_bi.config import Settings
from omni_bi.models import EventType

ROOT = Path(__file__).resolve().parents[2]
DOCS = sorted([ROOT / "readme.md", ROOT / "agents.md", *(ROOT / "docs").glob("*.md")])
SPEC = (ROOT / "docs" / "core_schemas_and_plugins_spec.md").read_text()
LINK_RE = re.compile(r"\]\(([^)\s]+)\)")


@pytest.mark.parametrize("doc", DOCS, ids=lambda p: p.name)
def test_relative_links_resolve(doc: Path) -> None:
    broken = [
        target
        for target in LINK_RE.findall(doc.read_text())
        if not target.startswith(("http://", "https://", "#", "mailto:"))
        and not (doc.parent / target.split("#")[0]).exists()
    ]
    assert not broken, f"{doc.name} has broken links: {broken}"


def test_every_event_type_is_documented() -> None:
    missing = [e for e in get_args(EventType) if f"`{e}`" not in SPEC]
    assert not missing, f"document these events in core_schemas_and_plugins_spec.md §6: {missing}"


def test_every_setting_is_in_env_example() -> None:
    example = (ROOT / ".env.example").read_text().upper()
    missing = [name.upper() for name in Settings.model_fields if name.upper() not in example]
    assert not missing, f"add these settings to .env.example: {missing}"


def test_every_route_is_documented(settings: Settings) -> None:
    app = create_app(settings)
    docs = SPEC + (ROOT / "docs" / "architecture.md").read_text()
    documented = {
        re.sub(r"\{[^}]+\}", "{}", p) for p in re.findall(r"(/(?:v1/|healthz)[\w/{}-]*)", docs)
    }
    missing = sorted(
        f"{sorted(r.methods or ())[0]} {r.path}"
        for r in app.routes
        if isinstance(r, APIRoute)
        and (r.path.startswith("/v1/") or r.path == "/healthz")
        and re.sub(r"\{[^}]+\}", "{}", r.path) not in documented
    )
    assert not missing, f"document these routes in core_schemas_and_plugins_spec.md §6.5: {missing}"

"""Self-documentation checks: docs must stay in sync with the code they describe."""

import json
import re
import types
from pathlib import Path
from typing import get_args

import pytest
from fastapi.routing import APIRoute

from omni_bi.api.app import create_app
from omni_bi.cli import app as cli_app
from omni_bi.config import Settings
from omni_bi.models import EventType, StepKind, StepStatus
from omni_bi.plugins.registry import PluginRegistry
from omni_bi.services import Services

ROOT = Path(__file__).resolve().parents[2]
DOCS = sorted([ROOT / "readme.md", ROOT / "agents.md", *(ROOT / "docs").rglob("*.md")])
USER_GUIDE_PATH = ROOT / "docs" / "guides" / "user_guide.md"
DEV_GUIDE_PATH = ROOT / "docs" / "guides" / "developer_guide.md"
CLI_GUIDE_PATH = ROOT / "docs" / "guides" / "cli_guide.md"
SPEC_PATH = ROOT / "docs" / "architecture" / "core_schemas_and_plugins_spec.md"
ARCH_PATH = ROOT / "docs" / "architecture" / "architecture.md"
SPEC = SPEC_PATH.read_text()
LINK_RE = re.compile(r"\]\(([^)\s]+)\)")


@pytest.mark.parametrize("doc", DOCS, ids=lambda p: str(p.relative_to(ROOT)))
def test_relative_links_resolve(doc: Path) -> None:
    broken = [
        target
        for target in LINK_RE.findall(doc.read_text())
        if not target.startswith(("http://", "https://", "#", "mailto:"))
        and not (doc.parent / target.split("#")[0]).exists()
    ]
    assert not broken, f"{doc.relative_to(ROOT)} has broken links: {broken}"


def _slugs(doc: Path) -> set[str]:
    """GitHub-style heading anchors (lowercase, punctuation dropped, spaces to hyphens)."""
    text = re.sub(r"```.*?```", "", doc.read_text(), flags=re.S)
    headings = re.findall(r"^#{1,6} +(.+?) *$", text, re.M)
    return {re.sub(r"[^\w\- ]", "", h.lower()).replace(" ", "-") for h in headings}


@pytest.mark.parametrize("doc", DOCS, ids=lambda p: str(p.relative_to(ROOT)))
def test_section_anchors_resolve(doc: Path) -> None:
    broken = []
    for target in LINK_RE.findall(doc.read_text()):
        if target.startswith(("http://", "https://", "mailto:")) or "#" not in target:
            continue
        path, anchor = target.split("#", 1)
        file = doc.parent / path if path else doc
        if file.suffix == ".md" and file.exists() and anchor not in _slugs(file):
            broken.append(target)
    assert not broken, f"{doc.relative_to(ROOT)} links to missing sections: {broken}"


def test_every_event_type_is_documented() -> None:
    missing = [e for e in get_args(EventType) if f"`{e}`" not in SPEC]
    assert not missing, f"document these events in core_schemas_and_plugins_spec.md §6: {missing}"


def test_every_setting_is_in_env_example() -> None:
    example = (ROOT / ".env.example").read_text().upper()
    missing = [name.upper() for name in Settings.model_fields if name.upper() not in example]
    assert not missing, f"add these settings to .env.example: {missing}"


def test_every_route_is_documented(settings: Settings) -> None:
    app = create_app(settings)
    docs = SPEC + ARCH_PATH.read_text()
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


# --- User, CLI, and developer guides ---

USER_GUIDE = USER_GUIDE_PATH.read_text()
DEV_GUIDE = DEV_GUIDE_PATH.read_text()
CLI_GUIDE = CLI_GUIDE_PATH.read_text()
GUIDES = {"user_guide.md": USER_GUIDE, "developer_guide.md": DEV_GUIDE, "cli_guide.md": CLI_GUIDE}
IMAGES = ROOT / "docs" / "images"
SHOTS = (ROOT / "web" / "e2e" / "guide.shots.ts").read_text()
IMAGE_RE = re.compile(r"!\[[^\]]*\]\((?:\.\./)?images/([^)\s]+)\)")


def test_user_guide_documents_every_setting() -> None:
    missing = [n.upper() for n in Settings.model_fields if f"`{n.upper()}`" not in USER_GUIDE]
    assert not missing, f"add these settings to docs/guides/user_guide.md: {missing}"


def test_user_guide_documents_every_builtin_plugin(settings: Settings) -> None:
    missing = [
        p.name
        for p in PluginRegistry.discover(settings).describe()
        if f"`{p.name}`" not in USER_GUIDE
    ]
    assert not missing, f"add these plugins to docs/guides/user_guide.md: {missing}"


def test_user_guide_documents_every_cli_command() -> None:
    names = [
        c.name or (c.callback.__name__ if c.callback else "") for c in cli_app.registered_commands
    ]
    missing = [n for n in names if f"omni-bi {n}" not in USER_GUIDE]
    assert not missing, f"add these CLI commands to docs/guides/user_guide.md: {missing}"


def test_cli_guide_documents_every_ops_subcommand() -> None:
    groups = {g.name: g.typer_instance for g in cli_app.registered_groups if g.name}
    missing: list[str] = []
    for group_name in ("compose", "k8s", "cloud"):
        sub = groups.get(group_name)
        assert sub is not None, f"missing CLI group: {group_name}"
        for cmd in sub.registered_commands:
            name = cmd.name or (cmd.callback.__name__ if cmd.callback else "")
            if f"vernier {group_name} {name}" not in CLI_GUIDE:
                missing.append(f"vernier {group_name} {name}")
    assert not missing, f"add these ops subcommands to docs/guides/cli_guide.md: {missing}"


def test_user_guide_documents_step_vocabulary() -> None:
    missing = [
        v for v in (*get_args(StepKind), *get_args(StepStatus)) if f"`{v}`" not in USER_GUIDE
    ]
    assert not missing, f"explain these step kinds/statuses in docs/guides/user_guide.md: {missing}"


def test_developer_guide_maps_every_module() -> None:
    py = [
        f"{p.relative_to(ROOT / 'src')}"
        for pkg in ("omni_bi", "vernier_contracts", "vernier_harness", "vernier_sandbox")
        for p in (ROOT / "src" / pkg).rglob("*.py")
    ]
    web = [
        f"{p.relative_to(ROOT)}"
        for p in (ROOT / "web" / "src").rglob("*.ts*")
        if ".test." not in p.name and "__fixtures__" not in p.parts and not p.name.endswith(".d.ts")
    ]
    missing = sorted(f for f in (*py, *web) if f"`{f}`" not in DEV_GUIDE)
    assert not missing, f"add these files to docs/guides/developer_guide.md §2: {missing}"


def test_developer_guide_documents_every_npm_script() -> None:
    scripts = json.loads((ROOT / "web" / "package.json").read_text())["scripts"]
    missing = [s for s in scripts if f"| `{s}` |" not in DEV_GUIDE]
    assert not missing, f"add these npm scripts to docs/guides/developer_guide.md §1: {missing}"


def test_guide_screenshots_exist_are_generated_and_used() -> None:
    referenced = {img for text in GUIDES.values() for img in IMAGE_RE.findall(text)}
    on_disk = {p.name for p in IMAGES.glob("*.png")}
    assert referenced <= on_disk, (
        f"missing images (run `npm run screenshots`): {referenced - on_disk}"
    )
    not_generated = sorted(i for i in on_disk if f"'{i}'" not in SHOTS)
    assert not not_generated, f"images not produced by web/e2e/guide.shots.ts: {not_generated}"
    assert on_disk <= referenced, f"unused images in docs/images: {on_disk - referenced}"


def _example_blocks() -> list[str]:
    blocks = re.findall(r"```python\n(# example:.*?)```", DEV_GUIDE, re.S)
    assert blocks, "developer_guide.md must contain runnable `# example:` code blocks"
    return blocks


async def test_developer_guide_plugin_example_runs(services: Services) -> None:
    await services.ingest("local_dataset", {"path": str(ROOT / "tests/fixtures/sample_sales.csv")})
    for i, code in enumerate(_example_blocks()):
        module = types.ModuleType(f"guide_example_{i}")
        exec(compile(code, f"developer_guide.md#example{i}", "exec"), module.__dict__)
        registry = PluginRegistry(services.settings)
        registry.register_module(module, origin="docs")
        for plugin in module.__dict__["PLUGINS"]:
            if hasattr(plugin, "execute") and not getattr(plugin, "requires_approval", False):
                result = await plugin.execute(services.context(), plugin.InputSchema())
                assert result.ok, result.error

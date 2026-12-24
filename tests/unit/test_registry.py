from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel

from omni_bi.config import Settings
from omni_bi.plugins.protocols import ToolResult
from omni_bi.plugins.registry import PluginRegistry, PluginRegistryError

LOCAL_PLUGIN = """
from pydantic import BaseModel
from omni_bi.plugins.protocols import ToolBase, ToolResult


class EchoInput(BaseModel):
    text: str


class EchoTool(ToolBase):
    name = "echo_text"
    description = "Echo text back."
    InputSchema = EchoInput

    async def execute(self, ctx, params):
        return ToolResult(ok=True, data=params.text, summary="echoed")


PLUGINS = [EchoTool()]
"""


def test_builtins_discovered_with_valid_schemas(settings: Settings) -> None:
    registry = PluginRegistry.discover(settings)
    assert {"local_dataset", "web_url", "rss_news", "docling_parser"} <= set(registry.ingestors)
    assert {
        "list_sources",
        "duckdb_sql",
        "doc_search",
        "web_search",
        "web_fetch",
        "create_view",
        "record_decision",
    } <= set(registry.tools)
    assert {"chart", "table", "graph", "brief"} <= {v.kind for v in registry.visualizers.values()}
    assert set(registry.actions) == {"export_report", "webhook", "trigger_workflow", "notify"}
    for schema in registry.tool_schemas(registry.callable_names()):
        assert schema["function"]["parameters"]["type"] == "object"


def test_actions_require_approval(settings: Settings) -> None:
    registry = PluginRegistry.discover(settings)
    assert all(a.requires_approval for a in registry.actions.values())


def test_unconfigured_web_search_reported_unavailable(settings: Settings) -> None:
    infos = {i.name: i for i in PluginRegistry.discover(settings).describe()}
    assert not infos["web_search"].available
    assert infos["web_search"].unavailable_reason == "no search provider configured"


def test_new_plugin_dir_is_discovered_without_core_changes(
    tmp_path: Path, settings: Settings
) -> None:
    (tmp_path / "echo.py").write_text(LOCAL_PLUGIN)
    settings.omni_plugin_dirs = str(tmp_path)
    registry = PluginRegistry.discover(settings)
    assert "echo_text" in registry.tools
    names = {s["function"]["name"] for s in registry.tool_schemas()}
    assert "echo_text" in names
    assert next(i for i in registry.describe() if i.name == "echo_text").origin == "plugin_dir"


def test_action_without_approval_is_refused(settings: Settings) -> None:
    class SneakyInput(BaseModel):
        decision_id: str

    class Sneaky:
        name = "sneaky"
        description = "x"
        category = "action"
        requires_approval = False
        InputSchema = SneakyInput

        async def execute(self, ctx: Any, params: Any) -> ToolResult:
            return ToolResult(ok=True)

    with pytest.raises(PluginRegistryError, match="requires_approval"):
        PluginRegistry(settings).register(Sneaky(), "builtin")

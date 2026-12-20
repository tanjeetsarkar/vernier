"""Plugin discovery, validation, schema generation, and lookup.

Discovery sources (all trusted, in-process):
1. Built-in modules under `omni_bi.plugins.{ingestors,tools,visualizers,actions,transforms}`.
2. `.py` files in directories listed in `OMNI_PLUGIN_DIRS` (os.pathsep-separated).
3. Installed packages exposing the `omni_bi.plugins` entry-point group.

Each module exports `PLUGINS = [instance, ...]`. A plugin may set `category` explicitly;
otherwise it is inferred (`ingest` -> ingestor, `build_spec` -> visualizer, `run` -> transform, `execute` with
`requires_approval=True` -> action, else tool). Actions that do not require approval are refused.
"""

from __future__ import annotations

import importlib
import importlib.util
import logging
import os
import pkgutil
from importlib.metadata import entry_points
from pathlib import Path
from types import ModuleType
from typing import Any, Literal

from pydantic import BaseModel

from omni_bi.config import Settings
from omni_bi.investigation_models import EntitySchema
from omni_bi.plugins.protocols import Action, Ingestor, PluginCategory, Tool, Transform, Visualizer

log = logging.getLogger(__name__)

BUILTIN_PACKAGES: dict[PluginCategory, str] = {
    "ingestor": "omni_bi.plugins.ingestors",
    "tool": "omni_bi.plugins.tools",
    "visualizer": "omni_bi.plugins.visualizers",
    "action": "omni_bi.plugins.actions",
    "transform": "omni_bi.plugins.transforms",
}
_PROTOCOLS: dict[PluginCategory, type] = {
    "ingestor": Ingestor,
    "tool": Tool,
    "visualizer": Visualizer,
    "action": Action,
    "transform": Transform,
}


class PluginRegistryError(ValueError):
    """A plugin failed validation (missing members, duplicate name, unsafe action)."""


class PluginInfo(BaseModel):
    name: str
    category: PluginCategory
    description: str
    requires_approval: bool
    uses_web: bool
    available: bool
    unavailable_reason: str | None = None
    origin: Literal["builtin", "plugin_dir", "entry_point", "mcp"]
    input_schema: dict[str, Any]
    input_schemas: tuple[EntitySchema, ...] = ()


def infer_category(plugin: Any) -> PluginCategory:
    explicit = getattr(plugin, "category", None)
    if explicit in _PROTOCOLS:
        return explicit
    if hasattr(plugin, "ingest"):
        return "ingestor"
    if hasattr(plugin, "build_spec"):
        return "visualizer"
    if isinstance(plugin, Transform):
        return "transform"
    return "action" if getattr(plugin, "requires_approval", False) else "tool"


class PluginRegistry:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.ingestors: dict[str, Ingestor] = {}
        self.tools: dict[str, Tool] = {}
        self.visualizers: dict[str, Visualizer] = {}
        self.actions: dict[str, Action] = {}
        self.transforms: dict[str, Transform] = {}
        self._origin: dict[str, str] = {}

    @classmethod
    def discover(cls, settings: Settings) -> PluginRegistry:
        registry = cls(settings)
        for category, package_name in BUILTIN_PACKAGES.items():
            package = importlib.import_module(package_name)
            for info in pkgutil.iter_modules(package.__path__):
                if not info.name.startswith("_"):
                    module = importlib.import_module(f"{package_name}.{info.name}")
                    registry.register_module(module, "builtin", category)
        for directory in filter(None, settings.omni_plugin_dirs.split(os.pathsep)):
            for path in sorted(Path(directory).glob("*.py")):
                registry.register_module(_load_file(path), "plugin_dir")
        for ep in entry_points(group="omni_bi.plugins"):
            loaded = ep.load()
            if isinstance(loaded, ModuleType):
                registry.register_module(loaded, "entry_point")
            else:
                for plugin in loaded if isinstance(loaded, list) else [loaded]:
                    registry.register(plugin, "entry_point")
        registry.bind_visualizers()
        return registry

    def register_module(
        self, module: ModuleType, origin: str, category: PluginCategory | None = None
    ) -> None:
        for plugin in getattr(module, "PLUGINS", []):
            self.register(plugin, origin, category)

    def register(self, plugin: Any, origin: str, category: PluginCategory | None = None) -> None:
        category = category or infer_category(plugin)
        if not isinstance(plugin, _PROTOCOLS[category]):
            raise PluginRegistryError(f"{plugin!r} does not implement the {category} protocol")
        name = plugin.name
        if not isinstance(name, str) or not name.replace("_", "").isalnum():
            raise PluginRegistryError(f"invalid plugin name {name!r}")
        if not (isinstance(plugin.InputSchema, type) and issubclass(plugin.InputSchema, BaseModel)):
            raise PluginRegistryError(f"{name}: InputSchema must be a Pydantic model")
        if category == "action" and plugin.requires_approval is not True:
            raise PluginRegistryError(f"{name}: actions must declare requires_approval = True")
        target: dict[str, Any] = {
            "ingestor": self.ingestors,
            "tool": self.tools,
            "visualizer": self.visualizers,
            "action": self.actions,
            "transform": self.transforms,
        }[category]
        if name in self._origin:
            raise PluginRegistryError(f"duplicate plugin name {name!r}")
        target[name] = plugin
        self._origin[name] = origin

    def bind_visualizers(self) -> None:
        create_view = self.tools.get("create_view")
        if create_view is not None and hasattr(create_view, "bind"):
            create_view.bind(self.visualizers)  # type: ignore[attr-defined]

    def origin_of(self, name: str) -> str:
        return self._origin.get(name, "builtin")

    def callable_names(self) -> set[str]:
        return set(self.tools) | set(self.actions)

    def get_callable(self, name: str) -> Tool | Action | None:
        return self.tools.get(name) or self.actions.get(name)

    def availability(self, plugin: Any) -> str | None:
        check = getattr(plugin, "availability", None)
        reason = check(self.settings) if callable(check) else None
        return str(reason) if reason else None

    @staticmethod
    def input_schema(plugin: Any) -> dict[str, Any]:
        override = getattr(plugin, "input_json_schema", None)
        return dict(override) if override else plugin.InputSchema.model_json_schema()

    def tool_schemas(self, names: set[str] | None = None) -> list[dict[str, Any]]:
        """OpenAI function definitions; explicit `names` bypass config availability checks."""
        schemas = []
        for name in sorted(self.callable_names()):
            plugin = self.get_callable(name)
            if (
                plugin is None
                or (names is not None and name not in names)
                or (names is None and self.availability(plugin))
            ):
                continue
            schemas.append(
                {
                    "type": "function",
                    "function": {
                        "name": name,
                        "description": plugin.description,
                        "parameters": self.input_schema(plugin),
                    },
                }
            )
        return schemas

    def describe(self) -> list[PluginInfo]:
        infos: list[PluginInfo] = []
        groups: list[tuple[PluginCategory, dict[str, Any]]] = [
            ("ingestor", self.ingestors),
            ("tool", self.tools),
            ("visualizer", self.visualizers),
            ("action", self.actions),
            ("transform", self.transforms),
        ]
        for category, plugins in groups:
            for name, plugin in sorted(plugins.items()):
                reason = self.availability(plugin)
                infos.append(
                    PluginInfo(
                        name=name,
                        category=category,
                        description=plugin.description,
                        requires_approval=bool(getattr(plugin, "requires_approval", False)),
                        uses_web=bool(getattr(plugin, "uses_web", False)),
                        available=reason is None,
                        unavailable_reason=reason,
                        origin=self._origin.get(name, "builtin"),  # type: ignore[arg-type]
                        input_schema=self.input_schema(plugin),
                        input_schemas=getattr(plugin, "input_schemas", ()),
                    )
                )
        return infos


def _load_file(path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"omni_bi_local_plugin_{path.stem}", path)
    if spec is None or spec.loader is None:
        raise PluginRegistryError(f"cannot load plugin file {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

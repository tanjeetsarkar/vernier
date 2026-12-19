"""The four plugin protocols and the shared execution context.

Every plugin exposes a unique ``name``, a ``description``, and a Pydantic ``InputSchema`` from
which the registry generates JSON Schema for both the API and LLM function calling.
Research tools additionally report a short public ``summary`` and allowlisted ``details`` in
their `ToolResult`; that is all the activity timeline ever shows about a tool's output.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, ClassVar, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, Field

from omni_bi.models import ActivityDetail, Dataset, Decision, Document, ViewSpec

if TYPE_CHECKING:
    from omni_bi.config import Settings
    from omni_bi.harness.llm import LLMClient
    from omni_bi.net.egress import SafeFetcher
    from omni_bi.net.search import SearchProvider
    from omni_bi.store.base import AnalyticsStore, BlobStore, MetadataStore

PluginCategory = Literal["ingestor", "tool", "visualizer", "action"]


@dataclass
class PluginContext:
    """Dependencies and per-run evidence state handed to plugins (never to the frontend)."""

    settings: Settings
    store: MetadataStore
    analytics: AnalyticsStore
    blobs: BlobStore
    llm: LLMClient
    fetcher: SafeFetcher
    search: SearchProvider | None = None
    run_id: str | None = None
    web_enabled: bool = False
    observed_ids: set[str] = field(default_factory=set[str])
    observed_urls: set[str] = field(default_factory=set[str])
    private_terms: set[str] = field(default_factory=set[str])

    @property
    def web_search_effective(self) -> bool:
        return self.web_enabled and self.search is not None


class IngestResult(BaseModel):
    documents: list[Document] = Field(default_factory=list)
    datasets: list[Dataset] = Field(default_factory=list)
    skipped_duplicates: int = 0
    warnings: list[str] = Field(default_factory=list)


class ToolResult(BaseModel):
    ok: bool
    data: Any = None
    citations: list[str] = Field(default_factory=list)
    view_spec: ViewSpec | None = None
    decision: Decision | None = None
    leads: list[str] = Field(default_factory=list)
    summary: str = ""
    details: list[ActivityDetail] = Field(default_factory=list)
    skipped: bool = False
    error: str | None = None


@runtime_checkable
class Ingestor(Protocol):
    name: str
    description: str
    InputSchema: type[BaseModel]

    async def ingest(self, ctx: PluginContext, params: Any) -> IngestResult: ...


@runtime_checkable
class Tool(Protocol):
    name: str
    description: str
    InputSchema: type[BaseModel]
    requires_approval: bool

    async def execute(self, ctx: PluginContext, params: Any) -> ToolResult: ...


@runtime_checkable
class Visualizer(Protocol):
    name: str
    kind: str
    description: str
    InputSchema: type[BaseModel]

    def build_spec(self, run_id: str, params: Any) -> ViewSpec: ...


@runtime_checkable
class Action(Protocol):
    name: str
    description: str
    InputSchema: type[BaseModel]
    requires_approval: bool

    async def execute(self, ctx: PluginContext, params: Any) -> ToolResult: ...


class ToolBase:
    """Optional convenience base for tools/actions: activity label and safe call details.

    ``uses_web`` tools are offered to the model only when the workspace has opted in.
    ``activity_label`` is the progress text shown while the tool runs.
    """

    name: ClassVar[str]
    description: ClassVar[str]
    InputSchema: ClassVar[type[BaseModel]]
    requires_approval: ClassVar[bool] = False
    uses_web: ClassVar[bool] = False
    activity_label: ClassVar[str] = "Running tool"

    def availability(self, settings: Settings) -> str | None:
        """Return a reason string if the plugin cannot run with this configuration."""
        return None

    def describe_call(self, params: Any) -> list[ActivityDetail]:
        """Allowlisted, redacted call details for the activity timeline (default: none)."""
        return []

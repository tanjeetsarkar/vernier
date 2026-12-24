"""The plugin protocols and the shared execution context.

Every plugin exposes a unique ``name``, a ``description``, and a Pydantic ``InputSchema`` from
which the registry generates JSON Schema for both the API and LLM function calling.
Research tools additionally report a short public ``summary`` and allowlisted ``details`` in
their `ToolResult`; that is all the activity timeline ever shows about a tool's output.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, ClassVar, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, Field

from omni_bi.acquisition_models import BlockedSource
from omni_bi.investigation_models import CanonicalEntity, EntitySchema, TransformResult
from omni_bi.learning_models import SqlFailureKind
from omni_bi.models import ActivityDetail, Dataset, Decision, Document, ViewSpec
from omni_bi.project_models import DEFAULT_PROJECT_ID

if TYPE_CHECKING:
    from omni_bi.config import Settings
    from omni_bi.harness.llm import LLMClient
    from omni_bi.net.acquisition import AcquisitionPipeline
    from omni_bi.net.egress import SafeFetcher
    from omni_bi.net.search import SearchProvider
    from omni_bi.store.base import AnalyticsStore, BlobStore, MetadataStore
    from omni_bi.telemetry import SourceOutcome, TelemetryStore

PluginCategory = Literal["ingestor", "tool", "visualizer", "action", "transform"]


@dataclass
class PluginContext:
    """Dependencies and per-run evidence state handed to plugins (never to the frontend)."""

    settings: Settings
    store: MetadataStore
    analytics: AnalyticsStore
    blobs: BlobStore
    llm: LLMClient
    fetcher: SafeFetcher
    acquisition: AcquisitionPipeline
    search: SearchProvider | None = None
    run_id: str | None = None
    approval_id: str | None = None
    web_enabled: bool = False
    project_id: str = DEFAULT_PROJECT_ID
    include_global_knowledge: bool = False
    observed_ids: set[str] = field(default_factory=set[str])
    observed_urls: set[str] = field(default_factory=set[str])
    private_terms: set[str] = field(default_factory=set[str])
    telemetry: TelemetryStore | None = None
    search_providers: tuple[SearchProvider, ...] = ()
    search_lead_sources: dict[str, str] = field(default_factory=dict[str, str])
    source_outcome: SourceOutcome | None = None

    @property
    def configured_search_providers(self) -> tuple[SearchProvider, ...]:
        candidates = (self.search, *self.search_providers)
        by_name: dict[str, SearchProvider] = {}
        for provider in candidates:
            if provider is not None:
                by_name.setdefault(provider.name, provider)
        return tuple(by_name.values())

    @property
    def web_search_effective(self) -> bool:
        return self.web_enabled and bool(self.configured_search_providers)


class IngestResult(BaseModel):
    documents: list[Document] = Field(default_factory=list)
    datasets: list[Dataset] = Field(default_factory=list)
    skipped_duplicates: int = 0
    warnings: list[str] = Field(default_factory=list)
    blocked_sources: list[BlockedSource] = Field(default_factory=list)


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
    sql_failure: SqlFailureKind | None = None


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


@runtime_checkable
class Transform(Protocol):
    name: str
    description: str
    input_schemas: tuple[EntitySchema, ...]
    cache_ttl_seconds: int
    version: str
    uses_web: bool
    InputSchema: type[BaseModel]

    async def run(
        self, ctx: PluginContext, entity: CanonicalEntity, params: Any
    ) -> TransformResult: ...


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

"""`brief`: cited Markdown narrative."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from omni_bi.models import ViewSpec, new_id, utcnow


class BriefInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    markdown: str = Field(max_length=20_000)
    citations: list[str] = Field(default_factory=list)


class BriefVisualizer:
    name = "brief_spec"
    kind = "brief"
    description = "{markdown: str, citations?: [doc_*/ds_* IDs]}"
    InputSchema = BriefInput

    def build_spec(self, run_id: str, params: BriefInput) -> ViewSpec:
        return ViewSpec(
            id=new_id("viz"),
            run_id=run_id,
            kind="brief",
            title="",
            spec={"markdown": params.markdown, "citations": params.citations},
            created_at=utcnow(),
        )


PLUGINS = [BriefVisualizer()]

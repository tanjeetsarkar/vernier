"""`record_decision`: persist an auditable Decision linked to evidence observed in this run."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from omni_bi.models import ActivityDetail, Decision, DecisionOption, new_id, utcnow
from omni_bi.plugins.protocols import PluginContext, ToolBase, ToolResult


class RecordDecisionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(max_length=200)
    recommendation: str
    rationale: str = Field(description="Separate measured facts from explanations/hypotheses")
    confidence: Literal["low", "medium", "high"]
    assumptions: list[str] = Field(default_factory=list)
    options: list[DecisionOption] = Field(default_factory=list)
    evidence_ids: list[str] = Field(
        min_length=1, description="doc_*/ds_*/viz_* IDs observed in this run"
    )


class RecordDecisionTool(ToolBase):
    name = "record_decision"
    description = (
        "Record a structured decision (recommendation, options, confidence, assumptions) linked "
        "to evidence IDs returned by earlier tools in this run."
    )
    InputSchema = RecordDecisionInput
    activity_label = "Recording the decision"

    async def execute(self, ctx: PluginContext, params: RecordDecisionInput) -> ToolResult:
        unobserved = [e for e in params.evidence_ids if e not in ctx.observed_ids]
        if unobserved:
            return ToolResult(
                ok=False,
                error=f"evidence not observed in this run: {unobserved}",
                summary="Decision refused: unverified evidence",
            )
        decision = Decision(
            id=new_id("dec"),
            run_id=ctx.run_id or "adhoc",
            created_at=utcnow(),
            **params.model_dump(),
        )
        return ToolResult(
            ok=True,
            data={"decision_id": decision.id, "title": decision.title},
            decision=decision,
            citations=[decision.id],
            summary=f"Decision recorded ({decision.confidence} confidence)",
            details=[ActivityDetail(label="Evidence", value=", ".join(decision.evidence_ids))],
        )


PLUGINS = [RecordDecisionTool()]

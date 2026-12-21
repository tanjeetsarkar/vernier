"""`record_decision`: persist an auditable Decision linked to evidence observed in this run."""

from __future__ import annotations

import logging
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from omni_bi.models import ActivityDetail, Decision, DecisionOption, new_id, utcnow
from omni_bi.plugins.protocols import PluginContext, ToolBase, ToolResult
from omni_bi.telemetry import domain_source_key

log = logging.getLogger(__name__)


async def record_decision_source_yield(ctx: PluginContext, decision: Decision) -> None:
    """Count only sources that can still be resolved in the persisted decision's project."""
    if ctx.telemetry is None or decision.project_id != ctx.project_id:
        return
    keys: set[str] = set()
    documents: set[str] = set()
    seen: set[str] = set()
    pending = decision.evidence_ids.copy()
    try:
        while pending:
            evidence_id = pending.pop()
            if evidence_id in seen:
                continue
            seen.add(evidence_id)
            if evidence_id.startswith("doc_"):
                doc = await ctx.store.get_document(evidence_id, project_id=ctx.project_id)
                if doc is not None:
                    documents.add(doc.id)
                    if key := domain_source_key(doc.source_uri):
                        keys.add(key)
            elif evidence_id.startswith("ds_"):
                dataset = await ctx.store.get_dataset(evidence_id, project_id=ctx.project_id)
                if dataset is not None and (key := domain_source_key(dataset.source_uri)):
                    keys.add(key)
            elif evidence_id.startswith("viz_"):
                view = await ctx.store.get_view(evidence_id, project_id=ctx.project_id)
                if view is not None:
                    pending.extend(view.source_ids)
        if keys or documents:
            await ctx.telemetry.record_source_citations(
                ctx.project_id, decision.id, keys, documents
            )
    except Exception as exc:
        log.warning("Decision source telemetry update failed (%s)", type(exc).__name__)


class RecordDecisionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(max_length=200)
    recommendation: str
    rationale: str = Field(description="Separate measured facts from explanations/hypotheses")
    confidence: Literal["low", "medium", "high"]
    assumptions: list[str] = Field(default_factory=list)
    options: list[DecisionOption] = Field(default_factory=list)
    evidence_ids: list[str] = Field(
        min_length=1,
        description="Exact full doc_*/ds_*/viz_* IDs returned/observed in this run (non-empty)",
    )


class RecordDecisionTool(ToolBase):
    name = "record_decision"
    description = (
        "Record a structured recommendation when the user asks for a decision or next steps "
        "(recommendation, options, confidence, assumptions) linked to exact `doc_*`/`ds_*`/`viz_*` "
        "IDs observed in this run. Separate measured facts from hypotheses in `rationale`. "
        "Calibrate `confidence` honestly: `high` when direct, complete evidence agrees; "
        "`medium` when evidence supports it with notable gaps or assumptions; "
        "`low` when evidence is incomplete, indirect, or conflicting."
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
            project_id=ctx.project_id,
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

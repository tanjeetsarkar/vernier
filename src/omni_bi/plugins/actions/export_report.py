"""`export_report`: write a self-contained Markdown/HTML/PDF/DOCX decision brief (+ Fact-Check Appendix)."""

from __future__ import annotations

import asyncio
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from omni_bi.models import ActivityDetail, Decision
from omni_bi.plugins.protocols import PluginContext, ToolBase, ToolResult
from omni_bi.reports.exporters import (
    export_decision_docx,
    export_decision_html,
    render_html_to_pdf_bytes,
)
from omni_bi.reports.fact_check import FactCheckAppendix, build_decision_fact_check_appendix
from omni_bi.reports.patcher import _appendix_markdown


class ExportReportInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision_id: str = Field(description="Exact dec_* ID returned by record_decision")
    format: Literal["md", "html", "pdf", "docx"] = "md"
    include_fact_check_appendix: bool = True


async def render_decision_markdown(
    ctx: PluginContext,
    decision: Decision,
    *,
    appendix: FactCheckAppendix | None = None,
) -> str:
    lines = [
        f"# {decision.title}",
        "",
        f"**Recommendation:** {decision.recommendation}",
        "",
        f"**Confidence:** {decision.confidence}",
        "",
        "## Rationale",
        "",
        decision.rationale,
        "",
    ]
    if decision.options:
        lines += ["## Options", ""]
        for opt in decision.options:
            lines.append(
                f"- **{opt.label}** — pros: {'; '.join(opt.pros) or 'n/a'}; "
                f"cons: {'; '.join(opt.cons) or 'n/a'}"
            )
        lines.append("")
    if decision.assumptions:
        lines += ["## Assumptions", "", *[f"- {a}" for a in decision.assumptions], ""]
    lines += ["## Evidence", ""]
    for eid in decision.evidence_ids:
        label = eid
        if eid.startswith("doc_") and (
            doc := await ctx.store.get_document(eid, project_id=ctx.project_id)
        ):
            label = f"{doc.title} — {doc.source_uri} (ingested {doc.ingested_at:%Y-%m-%d}, sha256 {doc.content_hash[:12]})"
        elif eid.startswith("ds_") and (
            ds := await ctx.store.get_dataset(eid, project_id=ctx.project_id)
        ):
            label = f"Dataset `{ds.name}` from {ds.source_uri} ({ds.row_count} rows, blob {ds.blob_hash[:12]})"
        elif eid.startswith("viz_") and (
            view := await ctx.store.get_view(eid, project_id=ctx.project_id)
        ):
            label = f"View: {view.title} ({view.kind})"
        lines.append(f"- `{eid}`: {label}")
    lines += [
        "",
        f"_Decision `{decision.id}` from run `{decision.run_id}`, recorded {decision.created_at:%Y-%m-%d %H:%M} UTC._",
    ]
    if appendix is not None:
        lines += ["", *_appendix_markdown(appendix)]
    return "\n".join(lines).rstrip() + "\n"


class ExportReportAction(ToolBase):
    name = "export_report"
    description = (
        "Export an existing recorded decision (by exact dec_* ID) as a local Markdown, HTML, "
        "PDF, or DOCX brief file (with optional Fact-Check Appendix). Call only when the user "
        "asks to export; pauses for user approval."
    )
    InputSchema = ExportReportInput
    requires_approval = True
    activity_label = "Exporting the decision brief"

    def describe_call(self, params: ExportReportInput) -> list[ActivityDetail]:
        return [
            ActivityDetail(label="Decision", value=params.decision_id),
            ActivityDetail(label="Format", value=params.format),
            ActivityDetail(
                label="Fact-Check Appendix",
                value="included" if params.include_fact_check_appendix else "omitted",
            ),
        ]

    async def execute(self, ctx: PluginContext, params: ExportReportInput) -> ToolResult:
        decision = await ctx.store.get_decision(params.decision_id)
        if decision is None or decision.project_id != ctx.project_id:
            return ToolResult(ok=False, error="decision not found", summary="Export failed")

        appendix = (
            await build_decision_fact_check_appendix(ctx, decision)
            if params.include_fact_check_appendix
            else None
        )
        if params.format == "pdf":
            html_body = export_decision_html(decision, appendix=appendix, for_pdf=True)
            raw_bytes = await asyncio.to_thread(render_html_to_pdf_bytes, html_body)
        elif params.format == "docx":
            raw_bytes = await asyncio.to_thread(
                export_decision_docx, decision, appendix=appendix
            )
        elif params.format == "html":
            raw_bytes = export_decision_html(decision, appendix=appendix).encode("utf-8")
        else:
            md_body = await render_decision_markdown(ctx, decision, appendix=appendix)
            raw_bytes = md_body.encode("utf-8")

        ctx.settings.export_dir.mkdir(parents=True, exist_ok=True)
        path = ctx.settings.export_dir / f"{decision.id}.{params.format}"
        path.write_bytes(raw_bytes)
        blob = await asyncio.to_thread(ctx.blobs.put_bytes, raw_bytes)
        return ToolResult(
            ok=True,
            data={
                "path": str(path),
                "blob_hash": blob,
                "format": params.format,
                "include_fact_check_appendix": params.include_fact_check_appendix,
            },
            summary=f"Exported {path.name}",
            details=[ActivityDetail(label="File", value=path.name)],
        )


PLUGINS = [ExportReportAction()]

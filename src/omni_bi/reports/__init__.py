"""Living multi-block report engine (models, deterministic patcher, exporters, synthesizer)."""

from omni_bi.reports.models import (
    BlockKind,
    LivingReport,
    ReportBlock,
    ReportExportRequest,
    ReportPatch,
    ReportPatchResult,
    ReportVersionSummary,
)
from omni_bi.reports.patcher import (
    apply_report_patches,
    export_report_html,
    export_report_markdown,
)
from omni_bi.reports.synthesizer import (
    build_followup_patches,
    build_initial_report,
    parse_llm_report_patches,
)

__all__ = [
    "BlockKind",
    "LivingReport",
    "ReportBlock",
    "ReportExportRequest",
    "ReportPatch",
    "ReportPatchResult",
    "ReportVersionSummary",
    "apply_report_patches",
    "build_followup_patches",
    "build_initial_report",
    "export_report_html",
    "export_report_markdown",
    "parse_llm_report_patches",
]

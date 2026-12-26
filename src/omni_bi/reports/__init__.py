"""Living multi-block report engine (models, deterministic patcher, exporters, synthesizer)."""

from omni_bi.reports.block_matcher import (
    SINGLETON_KINDS,
    resolve_patch_operation,
)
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
    "SINGLETON_KINDS",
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
    "resolve_patch_operation",
]

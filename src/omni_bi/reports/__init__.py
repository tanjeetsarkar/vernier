"""Living multi-block report engine (models, blueprints, diffs, reconciler, patcher, exporters)."""

from omni_bi.reports.block_matcher import (
    SINGLETON_KINDS,
    resolve_patch_operation,
)
from omni_bi.reports.blueprints import (
    DEFAULT_PACK_BLUEPRINTS,
    apply_blueprint_evolution,
    build_default_blueprint,
    infer_blueprint_from_existing_report,
    map_block_to_slot_id,
    refresh_slot_summaries,
)
from omni_bi.reports.chart_svg import (
    render_rich_viz_svg,
    svg_to_png_bytes,
)
from omni_bi.reports.diff_engine import (
    apply_locked_suggestion_to_report,
    compute_report_diff,
    merge_locked_suggestion_diffs,
)
from omni_bi.reports.exporters import (
    export_report_docx,
    export_report_pdf,
)
from omni_bi.reports.fact_check import (
    FactCheckAppendix,
    build_block_provenance,
    build_decision_fact_check_appendix,
    build_fact_check_appendix,
)
from omni_bi.reports.models import (
    BlockKind,
    BlockProvenanceResponse,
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
from omni_bi.reports.reconciler import (
    reconcile_turn_into_report,
    views_to_rich_viz_specs,
)
from omni_bi.reports.synthesizer import (
    build_followup_patches,
    build_initial_report,
    parse_llm_report_patches,
)

__all__ = [
    "DEFAULT_PACK_BLUEPRINTS",
    "SINGLETON_KINDS",
    "BlockKind",
    "BlockProvenanceResponse",
    "FactCheckAppendix",
    "LivingReport",
    "ReportBlock",
    "ReportExportRequest",
    "ReportPatch",
    "ReportPatchResult",
    "ReportVersionSummary",
    "apply_blueprint_evolution",
    "apply_locked_suggestion_to_report",
    "apply_report_patches",
    "build_block_provenance",
    "build_decision_fact_check_appendix",
    "build_default_blueprint",
    "build_fact_check_appendix",
    "build_followup_patches",
    "build_initial_report",
    "compute_report_diff",
    "export_report_docx",
    "export_report_html",
    "export_report_markdown",
    "export_report_pdf",
    "infer_blueprint_from_existing_report",
    "map_block_to_slot_id",
    "merge_locked_suggestion_diffs",
    "parse_llm_report_patches",
    "reconcile_turn_into_report",
    "refresh_slot_summaries",
    "render_rich_viz_svg",
    "resolve_patch_operation",
    "svg_to_png_bytes",
    "views_to_rich_viz_specs",
]

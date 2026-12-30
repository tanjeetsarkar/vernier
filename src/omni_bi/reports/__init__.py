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
from omni_bi.reports.diff_engine import (
    apply_locked_suggestion_to_report,
    compute_report_diff,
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
    "LivingReport",
    "ReportBlock",
    "ReportExportRequest",
    "ReportPatch",
    "ReportPatchResult",
    "ReportVersionSummary",
    "apply_blueprint_evolution",
    "apply_locked_suggestion_to_report",
    "apply_report_patches",
    "build_default_blueprint",
    "build_followup_patches",
    "build_initial_report",
    "compute_report_diff",
    "export_report_html",
    "export_report_markdown",
    "infer_blueprint_from_existing_report",
    "map_block_to_slot_id",
    "parse_llm_report_patches",
    "reconcile_turn_into_report",
    "refresh_slot_summaries",
    "resolve_patch_operation",
    "views_to_rich_viz_specs",
]

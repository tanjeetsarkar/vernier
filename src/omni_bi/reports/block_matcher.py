"""Deterministic report block matching to prevent duplicate blocks during follow-up patches."""

from __future__ import annotations

import re

from omni_bi.reports.models import BlockKind, LivingReport, ReportBlock, ReportPatch

SINGLETON_KINDS: frozenset[BlockKind] = frozenset(
    {
        BlockKind.EXECUTIVE_SUMMARY,
        BlockKind.KPI_STRIP,
        BlockKind.PROS_CONS,
        BlockKind.COMPARISON_MATRIX,
        BlockKind.ONTOLOGY_SNAPSHOT,
    }
)
TITLE_SIMILARITY_THRESHOLD = 0.55


def _tokenize(text: str) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9]+", text.lower()) if len(t) > 2}


def _similarity(a: str, b: str) -> float:
    ta, tb = _tokenize(a), _tokenize(b)
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def resolve_patch_operation(report: LivingReport, patch: ReportPatch) -> ReportPatch:
    """Prevent duplicate report blocks by matching exact IDs, singletons, or similar titles."""
    if patch.op != "append_block":
        return patch

    # 1. Exact block_id match -> always update in place.
    for block in report.blocks:
        if block.block_id == patch.block_id:
            return patch.model_copy(update={"op": "update_block"})

    # 2. Singleton kind match -> merge/update existing block instead of duplicating.
    if patch.kind in SINGLETON_KINDS:
        for block in report.blocks:
            if block.kind == patch.kind:
                return patch.model_copy(update={"op": "update_block", "block_id": block.block_id})

    # 3. Semantic title/topic overlap for narrative_section or chart (>= 0.55 Jaccard).
    if patch.title:
        best_block: ReportBlock | None = None
        best_score = 0.0
        for block in report.blocks:
            if block.kind == patch.kind:
                score = _similarity(block.title, patch.title)
                if score > best_score:
                    best_score = score
                    best_block = block
        if best_block is not None and best_score >= TITLE_SIMILARITY_THRESHOLD:
            return patch.model_copy(
                update={"op": "update_block", "block_id": best_block.block_id}
            )

    # 4. Genuinely new topic -> allow append_block.
    return patch

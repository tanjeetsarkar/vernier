"""Load bundled v2.1 Starter Packs from `src/omni_bi/onboarding/starter_packs/`."""

from __future__ import annotations

import json
from pathlib import Path

from omni_bi.onboarding.models import (
    LoadedStarterBundle,
    StarterPackManifest,
    StarterPackSummary,
)

STARTER_PACKS_ROOT = Path(__file__).resolve().parent / "starter_packs"
_ORDERED_PACK_IDS = (
    "procurement_dossier",
    "competitive_intel",
    "policy_financial_synthesis",
)


def _pack_dir(pack_id: str) -> Path:
    if "/" in pack_id or "\\" in pack_id or ".." in pack_id:
        raise KeyError(f"invalid starter pack id: {pack_id!r}")
    candidate = (STARTER_PACKS_ROOT / pack_id).resolve()
    if not candidate.is_relative_to(STARTER_PACKS_ROOT.resolve()) or not candidate.is_dir():
        raise KeyError(f"starter pack not found: {pack_id!r}")
    return candidate


def list_starter_packs() -> list[StarterPackSummary]:
    """Return summaries of all curated Starter Packs in deterministic beachhead order."""
    summaries: list[StarterPackSummary] = []
    for pack_id in _ORDERED_PACK_IDS:
        pdir = STARTER_PACKS_ROOT / pack_id
        if not (pdir / "manifest.json").is_file():
            continue
        manifest = StarterPackManifest.model_validate_json(
            (pdir / "manifest.json").read_text(encoding="utf-8")
        )
        bp_raw = json.loads((pdir / "blueprint.json").read_text(encoding="utf-8"))
        slots = bp_raw.get("slots", bp_raw) if isinstance(bp_raw, dict) else bp_raw
        summaries.append(
            StarterPackSummary(
                pack_id=manifest.pack_id,
                name=manifest.name,
                tagline=manifest.tagline,
                description=manifest.description,
                persona=manifest.persona,
                sample_files=[f.filename for f in manifest.sample_files],
                playbook_names=[p.name for p in manifest.playbooks],
                slot_count=len(slots) if isinstance(slots, list) else 0,
                suggested_prompts=list(manifest.suggested_prompts),
            )
        )
    return summaries


def load_starter_bundle(pack_id: str) -> LoadedStarterBundle:
    """Load manifest, blueprint slots, seed report, seed ontology, and playbook SKILL.md files."""
    pdir = _pack_dir(pack_id)
    manifest = StarterPackManifest.model_validate_json(
        (pdir / "manifest.json").read_text(encoding="utf-8")
    )
    bp_raw = json.loads((pdir / "blueprint.json").read_text(encoding="utf-8"))
    blueprint_slots = list(bp_raw.get("slots", bp_raw) if isinstance(bp_raw, dict) else bp_raw)
    seed_report = json.loads((pdir / "seed_report.json").read_text(encoding="utf-8"))
    seed_ontology = json.loads((pdir / "seed_ontology.json").read_text(encoding="utf-8"))
    playbooks: dict[str, str] = {}
    for ref in manifest.playbooks:
        skill_path = pdir / "playbooks" / ref.slug / "SKILL.md"
        if skill_path.is_file():
            playbooks[ref.slug] = skill_path.read_text(encoding="utf-8")
    return LoadedStarterBundle(
        manifest=manifest,
        blueprint_slots=blueprint_slots,
        seed_report=seed_report,
        seed_ontology=seed_ontology,
        playbook_files=playbooks,
    )


def sample_file_path(pack_id: str, filename: str) -> Path:
    """Return a validated absolute path inside `sample_data/`."""
    pdir = _pack_dir(pack_id)
    sample_root = (pdir / "sample_data").resolve()
    target = (sample_root / filename).resolve()
    if not target.is_relative_to(sample_root) or not target.is_file():
        raise FileNotFoundError(f"sample file not found: {pack_id}/{filename}")
    return target

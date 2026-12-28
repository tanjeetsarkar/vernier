"""Bridge exposing built-in and custom `ResearchPack`s as read-only Skills Catalog items."""

from __future__ import annotations

import hashlib

from omni_bi.plugins.packs import ResearchPack
from omni_bi.plugins.skill_models import SkillSpec


def research_pack_to_skill(pack: ResearchPack) -> SkillSpec:
    """Project a `ResearchPack` into a declarative `SkillSpec` without changing pack storage."""
    facets = "\n".join(f"- {f}" for f in pack.default_facets)
    entities = ", ".join(pack.entity_types)
    relations = ", ".join(pack.relation_types)
    keywords = ", ".join(pack.trigger_keywords) or "(default fallback)"
    body = (
        f"# {pack.name}\n\n"
        f"{pack.description}\n\n"
        f"**Trigger keywords:** {keywords}\n\n"
        f"## Default Research Facets\n{facets}\n\n"
        f"## Ontology Schema\n- **Entity types:** {entities}\n- **Relation types:** {relations}\n"
    )
    digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
    return SkillSpec(
        skill_id=f"pack:{pack.pack_id}",
        plugin_id=f"pack-{pack.pack_id}".replace("_", "-"),
        name=pack.pack_id.replace("_", "-"),
        description=pack.description[:1024],
        version="1.0.0",
        bundle_sha256=digest,
        allowed_tools=[],
        has_scripts=False,
        has_hooks=False,
        origin="builtin" if pack.is_builtin else "installed",
        status="active" if pack.enabled else "deprecated",
        scope="global",
        project_id=None,
        skill_md=body,
        resources=[],
    )

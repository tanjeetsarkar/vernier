"""`ego_explorer`: one focal entity and its neighbours, grouped by relation."""

from __future__ import annotations

from omni_bi.models import ViewSpec, new_id, utcnow
from omni_bi.view_models import EgoExplorerSpec


class EgoExplorerVisualizer:
    name = "ego_explorer_spec"
    kind = "ego_explorer"
    description = (
        "{focal_entity_id, focal_name, focal_type?, focal_summary?, neighbors?: [{entity_id, "
        "name, entity_type?, relation, direction?: outbound|inbound, evidence_doc_ids?: [str], "
        "confidence?: 0..1}]}"
    )
    InputSchema = EgoExplorerSpec

    def build_spec(self, run_id: str, params: EgoExplorerSpec) -> ViewSpec:
        # Deduplicate (entity, relation) pairs and order groups by relation for a stable layout.
        seen: set[tuple[str, str, str]] = set()
        neighbors = []
        for n in sorted(params.neighbors, key=lambda n: (n.relation, -n.confidence, n.name)):
            key = (n.entity_id, n.relation, n.direction)
            if key not in seen and n.entity_id != params.focal_entity_id:
                seen.add(key)
                neighbors.append(n)
        spec = params.model_copy(update={"neighbors": neighbors})
        return ViewSpec(
            id=new_id("viz"),
            run_id=run_id,
            kind="ego_explorer",
            title="",
            spec=spec.model_dump(mode="json"),
            created_at=utcnow(),
        )


PLUGINS = [EgoExplorerVisualizer()]

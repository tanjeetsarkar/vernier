"""`graph`: entity nodes + relations -> React Flow nodes/edges with a circular layout."""

from __future__ import annotations

import math

from pydantic import BaseModel, ConfigDict, Field

from omni_bi.models import ViewSpec, new_id, utcnow


class GraphNode(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    label: str
    type: str = "entity"


class GraphEdge(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: str
    target: str
    label: str = ""


class GraphInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    nodes: list[GraphNode] = Field(min_length=1, max_length=200)
    edges: list[GraphEdge] = Field(default_factory=list)


class GraphVisualizer:
    name = "graph_spec"
    kind = "graph"
    description = (
        "{nodes: [{id, label, type?}] (1-200), "
        "edges?: [{source: node_id, target: node_id, label?}]}"
    )
    InputSchema = GraphInput

    def build_spec(self, run_id: str, params: GraphInput) -> ViewSpec:
        radius = 80 + 30 * len(params.nodes)
        count = len(params.nodes)
        nodes = [
            {
                "id": n.id,
                "data": {"label": n.label, "type": n.type},
                "position": {
                    "x": round(radius * math.cos(2 * math.pi * i / count)),
                    "y": round(radius * math.sin(2 * math.pi * i / count)),
                },
            }
            for i, n in enumerate(params.nodes)
        ]
        known = {n.id for n in params.nodes}
        edges = [
            {"id": f"e{i}", "source": e.source, "target": e.target, "label": e.label}
            for i, e in enumerate(params.edges)
            if e.source in known and e.target in known
        ]
        return ViewSpec(
            id=new_id("viz"),
            run_id=run_id,
            kind="graph",
            title="",
            spec={"nodes": nodes, "edges": edges},
            created_at=utcnow(),
        )


PLUGINS = [GraphVisualizer()]

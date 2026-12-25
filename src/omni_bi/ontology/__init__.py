"""Typed domain ontology pipeline (schema, canonical resolver, strict JSON extractor)."""

from omni_bi.ontology.extractor import (
    MAX_BATCH_CHARS,
    MAX_TRIPLES_PER_BATCH,
    coerce_entity_type,
    coerce_relation_type,
    extract_triples_from_text,
    triples_to_ontology,
)
from omni_bi.ontology.resolver import (
    canonical_key,
    make_edge_id,
    make_node_id,
    merge_node,
    rank_subgraph,
    resolve_nodes_and_edges,
)
from omni_bi.ontology.schema import (
    CrossProjectLink,
    ExtractedTriple,
    OntologyEdge,
    OntologyExpandRequest,
    OntologyExpandResponse,
    OntologyNode,
    OntologySubgraphResponse,
)

__all__ = [
    "MAX_BATCH_CHARS",
    "MAX_TRIPLES_PER_BATCH",
    "CrossProjectLink",
    "ExtractedTriple",
    "OntologyEdge",
    "OntologyExpandRequest",
    "OntologyExpandResponse",
    "OntologyNode",
    "OntologySubgraphResponse",
    "canonical_key",
    "coerce_entity_type",
    "coerce_relation_type",
    "extract_triples_from_text",
    "make_edge_id",
    "make_node_id",
    "merge_node",
    "rank_subgraph",
    "resolve_nodes_and_edges",
    "triples_to_ontology",
]

"""Canonical alias deduplication, edge remapping, and anti-hairball top-N centrality ranker."""

from __future__ import annotations

import re
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Sequence

from omni_bi.ontology.schema import OntologyEdge, OntologyNode

_TRADEMARK_RE = re.compile(r"[™®©]|(?:\(tm\)|\(r\)|\(c\))", re.IGNORECASE)
_CORP_SUFFIXES = frozenset(
    {
        "tm",
        "inc",
        "incorporated",
        "llc",
        "ltd",
        "limited",
        "corp",
        "corporation",
        "plc",
        "pvt",
        "co",
    }
)


def canonical_key(name: str) -> str:
    """Normalize an entity display name into a deterministic deduplication key."""
    cleaned = _TRADEMARK_RE.sub("", name.strip())
    folded = unicodedata.normalize("NFKD", cleaned.casefold())
    ascii_ish = "".join(c for c in folded if not unicodedata.combining(c))
    tokens = re.findall(r"[a-z0-9]+", ascii_ish)
    while len(tokens) > 1 and tokens[-1] in _CORP_SUFFIXES:
        tokens.pop()
    key = "_".join(tokens)[:64].strip("_")
    return key or "entity"


def make_node_id(entity_type: str, label: str) -> str:
    """Build canonical node slug: `f'{entity_type.lower()}:{canonical_key}'`."""
    kind = re.sub(r"[^a-z0-9]+", "_", entity_type.strip().lower()).strip("_") or "attribute"
    return f"{kind}:{canonical_key(label)}"


def make_edge_id(source_node_id: str, relation: str, target_node_id: str) -> str:
    """Build canonical directed edge ID."""
    rel = re.sub(r"[^A-Z0-9]+", "_", relation.strip().upper()).strip("_") or "RELATED_TO"
    return f"{source_node_id}--{rel}--{target_node_id}"


def _dedupe(items: Sequence[str]) -> list[str]:
    return list(dict.fromkeys(i for i in items if i))


def merge_node(existing: OntologyNode, incoming: OntologyNode) -> OntologyNode:
    """Merge `incoming` into `existing`, keeping `existing.node_id` stable for FK integrity."""
    entity_type = (
        "Subject"
        if existing.entity_type == "Subject" or incoming.entity_type == "Subject"
        else existing.entity_type
    )
    existing_lower = existing.label.strip().lower()
    extra_aliases = [
        a
        for a in [incoming.label, *incoming.aliases]
        if a.strip() and a.strip().lower() != existing_lower
    ]
    aliases = _dedupe([*existing.aliases, *extra_aliases])
    summary = (
        incoming.summary
        if len(incoming.summary.strip()) > len(existing.summary.strip())
        else existing.summary
    )
    return existing.model_copy(
        update={
            "entity_type": entity_type,
            "aliases": aliases,
            "summary": summary,
            "source_ids": _dedupe([*existing.source_ids, *incoming.source_ids]),
            "report_block_ids": _dedupe([*existing.report_block_ids, *incoming.report_block_ids]),
            "mention_count": existing.mention_count + max(1, incoming.mention_count),
            "updated_at": max(existing.updated_at, incoming.updated_at),
        }
    )


def resolve_nodes_and_edges(
    nodes: Sequence[OntologyNode],
    edges: Sequence[OntologyEdge],
) -> tuple[list[OntologyNode], list[OntologyEdge]]:
    """Deduplicate nodes by `canonical_key` and rewrite/filter edge endpoints consistently."""
    by_key: dict[str, OntologyNode] = {}
    id_remap: dict[str, str] = {}

    for node in nodes:
        key = canonical_key(node.label)
        current = by_key.get(key)
        if current is None:
            by_key[key] = node
            id_remap[node.node_id] = node.node_id
        else:
            merged = merge_node(current, node)
            by_key[key] = merged
            id_remap[node.node_id] = merged.node_id

    valid_ids = {n.node_id for n in by_key.values()}
    resolved_edges: dict[str, OntologyEdge] = {}
    for edge in edges:
        src = id_remap.get(edge.source_node_id, edge.source_node_id)
        dst = id_remap.get(edge.target_node_id, edge.target_node_id)
        if src == dst or src not in valid_ids or dst not in valid_ids:
            continue
        eid = make_edge_id(src, edge.relation, dst)
        existing = resolved_edges.get(eid)
        if existing is None or (
            not existing.evidence_quote and edge.evidence_quote
        ):
            resolved_edges[eid] = edge.model_copy(
                update={
                    "edge_id": eid,
                    "source_node_id": src,
                    "target_node_id": dst,
                }
            )
    return list(by_key.values()), list(resolved_edges.values())


def rank_subgraph(
    nodes: Sequence[OntologyNode],
    edges: Sequence[OntologyEdge],
    *,
    limit: int = 25,
    entity_types: Sequence[str] | None = None,
    focal_node_id: str | None = None,
) -> tuple[list[OntologyNode], list[OntologyEdge], str | None]:
    """Return focal node plus top `limit - 1` nodes ranked by `mention_count + degree`."""
    cap = max(1, limit)
    if entity_types:
        allowed = {t.strip().lower() for t in entity_types if t.strip()}
        filtered_nodes = [n for n in nodes if n.entity_type.lower() in allowed]
    else:
        filtered_nodes = list(nodes)

    if not filtered_nodes:
        return [], [], None

    node_ids = {n.node_id for n in filtered_nodes}
    filtered_edges = [
        e for e in edges if e.source_node_id in node_ids and e.target_node_id in node_ids
    ]

    degree: Counter[str] = Counter()
    neighbors: dict[str, set[str]] = defaultdict(set)
    for e in filtered_edges:
        degree[e.source_node_id] += 1
        degree[e.target_node_id] += 1
        neighbors[e.source_node_id].add(e.target_node_id)
        neighbors[e.target_node_id].add(e.source_node_id)

    def sort_key(n: OntologyNode) -> tuple[int, int, str]:
        return (-(n.mention_count + degree[n.node_id]), -n.mention_count, n.label.lower())

    by_id = {n.node_id: n for n in filtered_nodes}
    focal: OntologyNode | None = None
    if focal_node_id and focal_node_id in by_id:
        focal = by_id[focal_node_id]
    else:
        subjects = [n for n in filtered_nodes if n.entity_type.lower() == "subject"]
        pool = subjects if subjects else filtered_nodes
        focal = min(pool, key=sort_key)

    direct_ids = neighbors.get(focal.node_id, set())
    others = [n for n in filtered_nodes if n.node_id != focal.node_id]
    connected = sorted((n for n in others if n.node_id in direct_ids), key=sort_key)
    rest = sorted((n for n in others if n.node_id not in direct_ids), key=sort_key)

    selected = [focal, *connected, *rest][:cap]
    selected_ids = {n.node_id for n in selected}
    selected_edges = [
        e
        for e in filtered_edges
        if e.source_node_id in selected_ids and e.target_node_id in selected_ids
    ]
    return selected, selected_edges, focal.node_id

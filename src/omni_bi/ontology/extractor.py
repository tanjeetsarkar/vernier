"""Small-model-safe strict JSON triple extractor constrained to active ResearchPack types."""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Sequence
from datetime import datetime

from omni_bi.harness.llm import LLMClient, chat_with_options, extract_json_object
from omni_bi.models import utcnow
from omni_bi.ontology.resolver import (
    canonical_key,
    make_edge_id,
    make_node_id,
    resolve_nodes_and_edges,
)
from omni_bi.ontology.schema import ExtractedTriple, OntologyEdge, OntologyNode
from omni_bi.plugins.packs import BUILTIN_PACKS, ResearchPack
from omni_bi.telemetry_usage import record_scoped_llm_usage

log = logging.getLogger(__name__)

MAX_BATCH_CHARS = 2_500
MAX_TRIPLES_PER_BATCH = 8
MAX_QUOTE_CHARS = 240
DEFAULT_ENTITY_TYPE = "Attribute"
DEFAULT_RELATION_TYPE = "RELATED_TO"


def coerce_entity_type(raw_type: str, pack: ResearchPack) -> str:
    """Match `raw_type` against `pack.entity_types` case-insensitively; else `'Attribute'`."""
    candidate = raw_type.strip().lower()
    for allowed in pack.entity_types:
        if allowed.lower() == candidate:
            return allowed
    return DEFAULT_ENTITY_TYPE


def coerce_relation_type(raw_rel: str, pack: ResearchPack) -> str:
    """Normalize `raw_rel` against `pack.relation_types`; else `'RELATED_TO'`."""
    norm = re.sub(r"[^A-Z0-9]+", "_", raw_rel.strip().upper()).strip("_")
    for allowed in pack.relation_types:
        if allowed.upper() == norm:
            return allowed
    return DEFAULT_RELATION_TYPE


async def extract_triples_from_text(
    text: str,
    *,
    llm: LLMClient,
    pack: ResearchPack | None = None,
    max_chars: int = MAX_BATCH_CHARS,
    max_triples: int = MAX_TRIPLES_PER_BATCH,
) -> list[ExtractedTriple]:
    """Extract at most `max_triples` typed triples from `text[:max_chars]` via strict JSON."""
    snippet = text.strip()[: max(1, max_chars)]
    if not snippet:
        return []
    active_pack = pack or BUILTIN_PACKS[0]
    cap = max(1, min(max_triples, MAX_TRIPLES_PER_BATCH))

    system = (
        "Extract factual entity-relationship triples from the text. "
        f"Return strictly JSON with at most {cap} triples: "
        '{"triples": [{"source": "...", "source_type": "...", "relation": "...", '
        '"target": "...", "target_type": "...", "quote": "..."}]}. '
        f"Allowed entity types: {', '.join(active_pack.entity_types)}. "
        f"Allowed relation types: {', '.join(active_pack.relation_types)}."
    )
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": snippet},
    ]
    fast_model = str(getattr(llm, "fast_model", None) or llm.model)
    parsed: object = None
    max_attempts = 2
    for attempt in range(1, max_attempts + 1):
        try:
            started = time.monotonic()
            response = await chat_with_options(
                llm,
                messages,
                [],
                temperature=0.0,
                response_format={"type": "json_object"},
                tier="fast",
                max_tokens=1200,
                extra_body={"reasoning": {"enabled": False}},
            )
            latency_ms = int((time.monotonic() - started) * 1000)
            await record_scoped_llm_usage(
                model=fast_model,
                tier="fast",
                prompt_tokens=response.prompt_tokens,
                completion_tokens=response.completion_tokens,
                latency_ms=latency_ms,
                metadata={"purpose": "ontology_extract", "attempt": attempt},
            )
            if not response.content:
                log.warning(
                    "ontology extraction returned empty content (model=%s, completion_tokens=%d, latency_ms=%d, attempt=%d/%d)",
                    fast_model,
                    response.completion_tokens,
                    latency_ms,
                    attempt,
                    max_attempts,
                )
                continue
            extracted = extract_json_object(response.content)
            parsed = json.loads(extracted)
            if isinstance(parsed, dict) and isinstance(parsed.get("triples"), list):
                break
            log.warning(
                "ontology extraction returned JSON without triples list (model=%s, attempt=%d/%d)",
                fast_model,
                attempt,
                max_attempts,
            )
            parsed = None
        except json.JSONDecodeError as exc:
            log.warning(
                "ontology extraction returned invalid JSON (%s, model=%s, attempt=%d/%d)",
                exc,
                fast_model,
                attempt,
                max_attempts,
            )
            parsed = None
        except Exception as exc:
            log.warning(
                "ontology triple extraction failed (%s: %s, attempt=%d/%d)",
                type(exc).__name__,
                exc,
                attempt,
                max_attempts,
            )
            return []

    raw_triples = parsed.get("triples") if isinstance(parsed, dict) else None
    if not isinstance(raw_triples, list):
        return []

    out: list[ExtractedTriple] = []
    for item in raw_triples:
        if len(out) >= cap:
            break
        if not isinstance(item, dict):
            continue
        source = str(item.get("source") or "").strip()
        target = str(item.get("target") or "").strip()
        if not source or not target:
            continue
        if canonical_key(source) == canonical_key(target):
            continue
        out.append(
            ExtractedTriple(
                source=source[:120],
                source_type=coerce_entity_type(str(item.get("source_type") or ""), active_pack),
                relation=coerce_relation_type(str(item.get("relation") or ""), active_pack),
                target=target[:120],
                target_type=coerce_entity_type(str(item.get("target_type") or ""), active_pack),
                quote=str(item.get("quote") or "").strip()[:MAX_QUOTE_CHARS],
            )
        )
    log.info("ontology extraction produced %d triple(s) (model=%s)", len(out), fast_model)
    return out


def triples_to_ontology(
    triples: Sequence[ExtractedTriple],
    *,
    project_id: str,
    source_id: str,
    now: datetime | None = None,
) -> tuple[list[OntologyNode], list[OntologyEdge]]:
    """Convert validated triples into deduplicated `OntologyNode` and `OntologyEdge` lists."""
    ts = now or utcnow()
    nodes: list[OntologyNode] = []
    edges: list[OntologyEdge] = []
    for triple in triples:
        src_id = make_node_id(triple.source_type, triple.source)
        dst_id = make_node_id(triple.target_type, triple.target)
        nodes.append(
            OntologyNode(
                node_id=src_id,
                project_id=project_id,
                label=triple.source,
                entity_type=triple.source_type,
                source_ids=[source_id] if source_id else [],
                mention_count=1,
                updated_at=ts,
            )
        )
        nodes.append(
            OntologyNode(
                node_id=dst_id,
                project_id=project_id,
                label=triple.target,
                entity_type=triple.target_type,
                source_ids=[source_id] if source_id else [],
                mention_count=1,
                updated_at=ts,
            )
        )
        edges.append(
            OntologyEdge(
                edge_id=make_edge_id(src_id, triple.relation, dst_id),
                project_id=project_id,
                source_node_id=src_id,
                target_node_id=dst_id,
                relation=triple.relation,
                evidence_quote=triple.quote,
                source_id=source_id,
                confidence=0.85,
                created_at=ts,
            )
        )
    return resolve_nodes_and_edges(nodes, edges)

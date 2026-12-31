"""Built-in and custom ResearchPack registry and deterministic query matcher.

A ResearchPack bundles default orthogonal research facets, domain entity/relation types for the
ontology extractor, and optional transform suggestions surfaced by the Extensions UI.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from pydantic import BaseModel, ConfigDict, Field

from omni_bi.harness.intents import WORD_RE
from vernier_contracts.reports_v2 import SectionSlot

_UNIT_KEYWORDS = frozenset({"mg", "mcg", "ml"})


class ResearchPack(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pack_id: str
    name: str
    description: str
    trigger_keywords: list[str]
    default_facets: list[str]
    entity_types: list[str]
    relation_types: list[str]
    suggested_transforms: list[str] = Field(default_factory=list)
    blueprint_slots: list[SectionSlot] = Field(default_factory=list)
    enabled: bool = True
    is_builtin: bool = True


BUILTIN_PACKS: list[ResearchPack] = [
    ResearchPack(
        pack_id="general",
        name="General Intelligence",
        description="Broad multi-angle research for any subject, market, or concept.",
        trigger_keywords=[],
        default_facets=[
            "Overview & Core Definition",
            "Key Metrics & Quantitative Data",
            "Alternatives & Competitors",
            "User Sentiment & Reviews",
            "Pros, Cons & Risks",
        ],
        entity_types=[
            "Subject",
            "Organization",
            "Competitor",
            "Attribute",
            "Strength",
            "Risk",
            "Metric",
            "Person",
        ],
        relation_types=[
            "COMPETES_WITH",
            "ALTERNATIVE_TO",
            "MADE_BY",
            "HAS_STRENGTH",
            "HAS_RISK",
            "MEASURED_BY",
            "RELATED_TO",
        ],
    ),
    ResearchPack(
        pack_id="pharma_medicine",
        name="Medicine & Healthcare",
        description=(
            "Clinical evidence, active ingredients, alternatives, side effects, "
            "and patient reviews."
        ),
        trigger_keywords=[
            "medicine",
            "drug",
            "tablet",
            "mg",
            "dosage",
            "therapy",
            "vaccine",
            "supplement",
        ],
        default_facets=[
            "Overview & Mechanism of Action",
            "Clinical Efficacy & Regulatory Data",
            "Competing Medicines & Generics",
            "Patient & Clinician Reviews",
            "Side Effects, Contraindications & Pros/Cons",
        ],
        entity_types=[
            "Subject",
            "Organization",
            "Competitor",
            "Ingredient",
            "Strength",
            "Risk",
            "Metric",
        ],
        relation_types=[
            "CONTAINS",
            "MADE_BY",
            "COMPETES_WITH",
            "ALTERNATIVE_TO",
            "TREATS",
            "HAS_RISK",
            "HAS_STRENGTH",
        ],
        suggested_transforms=["healthcare_npi_cms", "wikidata_academic"],
    ),
    ResearchPack(
        pack_id="software_tech",
        name="Software & SaaS",
        description=(
            "Architecture, benchmarks, competing tools, pricing tiers, and developer reviews."
        ),
        trigger_keywords=[
            "software",
            "saas",
            "app",
            "framework",
            "database",
            "library",
            "tool",
            "platform",
            "api",
        ],
        default_facets=[
            "Overview & Core Capabilities",
            "Benchmarks, Datasets & Performance",
            "Similar Software & Competitors",
            "Pricing & Ecosystem Integrations",
            "Developer Reviews, Pros & Cons",
        ],
        entity_types=[
            "Subject",
            "Organization",
            "Competitor",
            "Feature",
            "Strength",
            "Risk",
            "Metric",
        ],
        relation_types=[
            "MADE_BY",
            "COMPETES_WITH",
            "ALTERNATIVE_TO",
            "INTEGRATES_WITH",
            "HAS_FEATURE",
            "HAS_STRENGTH",
            "HAS_RISK",
            "OUTPERFORMS",
        ],
        suggested_transforms=["web_pivot"],
    ),
    ResearchPack(
        pack_id="finance_market",
        name="Companies & Markets",
        description=(
            "Business model, financial metrics, competitors, filings, and market risks."
        ),
        trigger_keywords=[
            "company",
            "stock",
            "revenue",
            "market",
            "competitor",
            "earnings",
            "startup",
            "valuation",
        ],
        default_facets=[
            "Business Model & Overview",
            "Financial Metrics & Market Data",
            "Key Competitors & Market Share",
            "Recent News & Analyst Sentiment",
            "Strategic Strengths & Risks",
        ],
        entity_types=[
            "Subject",
            "Organization",
            "Competitor",
            "Product",
            "Strength",
            "Risk",
            "Metric",
            "Person",
        ],
        relation_types=[
            "COMPETES_WITH",
            "OWNS",
            "LED_BY",
            "HAS_STRENGTH",
            "HAS_RISK",
            "MEASURED_BY",
        ],
        suggested_transforms=["sec_edgar", "rdap_ct"],
    ),
]


def get_pack_by_id(
    pack_id: str, packs: Sequence[ResearchPack] | None = None
) -> ResearchPack | None:
    """Return the pack matching `pack_id`, or `None` if not present."""
    pool = packs if packs is not None else BUILTIN_PACKS
    for pack in pool:
        if pack.pack_id == pack_id:
            return pack
    return None


def _keyword_matches(keyword: str, q_lower: str, tokens: set[str]) -> bool:
    kw = keyword.strip().lower()
    if not kw:
        return False
    if " " in kw:
        return re.search(rf"\b{re.escape(kw)}\b", q_lower) is not None
    if kw in tokens:
        return True
    if kw in _UNIT_KEYWORDS:
        return re.search(rf"(?<=\d){re.escape(kw)}\b", q_lower) is not None
    return False


def select_pack_for_query(
    query: str, packs: Sequence[ResearchPack] | None = None
) -> ResearchPack:
    """Select the best enabled ResearchPack for `query`, falling back to `general`.

    Single-word keywords match whole tokens (avoiding false positives like `app` in `apple`);
    multi-word keywords use word-boundary matching; unit tokens like `mg` also match `500mg`.
    Ties break deterministically by order in `packs`.
    """
    pool = list(packs) if packs is not None else BUILTIN_PACKS
    enabled = [p for p in pool if p.enabled]
    q_lower = query.lower()
    tokens = set(WORD_RE.findall(q_lower))

    best_pack: ResearchPack | None = None
    best_score = 0
    for pack in enabled:
        if pack.pack_id == "general":
            continue
        score = sum(
            1 for kw in dict.fromkeys(k.lower() for k in pack.trigger_keywords)
            if _keyword_matches(kw, q_lower, tokens)
        )
        if score > best_score:
            best_score = score
            best_pack = pack

    if best_pack is not None:
        return best_pack
    fallback = get_pack_by_id("general", enabled)
    return fallback if fallback is not None else BUILTIN_PACKS[0]

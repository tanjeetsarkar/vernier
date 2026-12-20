"""Non-destructive entity matching and reversible identity groups."""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
from collections.abc import Awaitable, Callable, Iterable
from typing import NamedTuple

from omni_bi.investigation_models import EntityCandidate, ResolutionJudgement, Statement

_SUFFIXES = frozenset(
    {"pvt", "ltd", "limited", "llc", "inc", "incorporated", "corp", "corporation", "plc"}
)
_COMMON = frozenset({"hospital", "group", "services", "international", "company", "health"})
_COUNTRIES = {
    "cin": "IN",
    "din": "IN",
    "ein": "US",
    "cik": "US",
    "npi": "US",
    "uk_company_number": "GB",
}
_IDENTIFIERS = frozenset({*_COUNTRIES, "lei", "domain", "orcid"})


def normalized(text: str) -> str:
    folded = unicodedata.normalize("NFKD", text.casefold())
    return " ".join(
        re.findall(r"[^\W_]+", "".join(c for c in folded if not unicodedata.combining(c)))
    )


def name_tokens(text: str) -> set[str]:
    return {token for token in normalized(text).split() if token not in _SUFFIXES}


def _valid_npi(digits: str) -> bool:
    if not re.fullmatch(r"[12][0-9]{9}", digits):
        return False
    terms = (
        int(value) * (1 + offset % 2) for offset, value in enumerate(reversed("80840" + digits))
    )
    return sum(value - 9 if value > 9 else value for value in terms) % 10 == 0


def identity_keys(entity: EntityCandidate) -> dict[tuple[str, str], str]:
    keys: dict[tuple[str, str], str] = {}
    for kind, value in entity.identifiers.items():
        kind = kind.casefold()
        if kind not in _IDENTIFIERS:
            continue
        country = _COUNTRIES.get(kind, "")
        if country and entity.country and entity.country != country:
            continue
        if kind == "domain":
            value = value.strip().rstrip(".").lower()
            if "." not in value or not re.fullmatch(r"[a-z0-9.-]+", value):
                continue
        else:
            value = re.sub(r"[\s-]", "", value).upper()
            if kind == "cik" and value.isascii() and value.isdecimal():
                value = value.lstrip("0") or "0"
            if kind == "npi" and not _valid_npi(value):
                continue
        if value:
            keys[kind, country] = value
    return keys


class ResolutionGraph:
    def __init__(self, judgements: Iterable[ResolutionJudgement]) -> None:
        self.parents: dict[str, str] = {}
        self.negative: list[tuple[str, str]] = []
        for record in judgements:
            if record.decision == "POSITIVE":
                self.join(record.entity_a, record.entity_b)
            elif record.decision == "NEGATIVE":
                self.negative.append((record.entity_a, record.entity_b))

    def root(self, entity_id: str) -> str:
        current = entity_id
        while (parent := self.parents.get(current, current)) != current:
            current = parent
        if current != entity_id:
            self.parents[entity_id] = current
        return current

    def can_join(self, a: str, b: str) -> bool:
        groups = {self.root(a), self.root(b)}
        return not any({self.root(x), self.root(y)} <= groups for x, y in self.negative)

    def join(self, a: str, b: str) -> None:
        first, second = sorted((self.root(a), self.root(b)))
        if first != second:
            self.parents[second] = first


class CandidateMatch(NamedTuple):
    entity_id: str
    score: float
    automatic: bool
    reason: str


class NameBlock(NamedTuple):
    entity_id: str
    tokens: list[str]
    country: str | None


NameBlocker = Callable[[list[str], str | None, list[NameBlock]], Awaitable[set[str]]]


def _same_person(probe: EntityCandidate, other: EntityCandidate, exact: set[str]) -> bool:
    if exact & {"din", "npi", "orcid", "domain"}:
        return True
    return all(
        (value := normalized(probe.identifiers.get(key, "")))
        and value == normalized(other.identifiers.get(key, ""))
        for key in ("organization", "city")
    )


async def resolve_candidates(
    entity: EntityCandidate,
    candidates: list[EntityCandidate],
    judgements: list[ResolutionJudgement],
    block: NameBlocker,
) -> list[CandidateMatch]:
    graph = ResolutionGraph(judgements)
    judged = {tuple(sorted((j.entity_a, j.entity_b))) for j in judgements}
    others = [
        item
        for item in candidates
        if item.id != entity.id
        and item.schema_type == entity.schema_type
        and graph.root(entity.id) != graph.root(item.id)
        and tuple(sorted((item.id, entity.id))) not in judged
        and graph.can_join(entity.id, item.id)
    ]
    if not others:
        return []
    tokens = name_tokens(entity.primary_name)
    token_sets = {item.id: name_tokens(item.primary_name) for item in others}
    blocked = await block(
        sorted(tokens),
        entity.country,
        [NameBlock(item.id, sorted(token_sets[item.id]), item.country) for item in others],
    )
    frequency = Counter(token for item in token_sets.values() for token in item)
    source_keys = identity_keys(entity)
    results = []
    for item in others:
        target_keys = identity_keys(item)
        shared = source_keys.keys() & target_keys.keys()
        if any(source_keys[key] != target_keys[key] for key in shared):
            continue
        exact = {kind for kind, _ in shared}
        safe_person = entity.schema_type != "Person" or _same_person(entity, item, exact)
        if exact:
            results.append(CandidateMatch(item.id, 1.0, safe_person, "Matching public identifier"))
        elif item.id in blocked:
            other = token_sets[item.id]
            weights = {
                token: math.log1p((1 + len(others)) / (1 + frequency[token]))
                * (0.2 if token in _COMMON else 1.0)
                for token in tokens | other
            }
            score = sum(weights[token] for token in tokens & other) / sum(weights.values())
            if score >= 0.5:
                # Fuzzy matching alone is evidence for a suggestion, not a destructive merge.
                auto = score >= 0.95 and safe_person and bool((tokens & other) - _COMMON)
                results.append(CandidateMatch(item.id, score, auto, "Similar normalized names"))
    return sorted(results, key=lambda result: (-result.score, result.entity_id))


_SINGLE_VALUE = frozenset(
    {
        "address",
        "status",
        "accreditation_status",
        "registration_status",
        "birth_date",
        "incorporation_date",
    }
)


def apply_contradictions(
    statements: Iterable[Statement], graph: ResolutionGraph
) -> list[Statement]:
    active = {"unreviewed", "corroborated", "contested"}
    values: dict[tuple[str, str], set[str]] = {}
    items = list(statements)
    for evidence in items:
        if evidence.opinion_state in active and evidence.prop in _SINGLE_VALUE:
            key = graph.root(evidence.entity_id), evidence.prop
            values.setdefault(key, set()).add(normalized(evidence.value))
    output = []
    for evidence in items:
        if evidence.opinion_state in active:
            key = graph.root(evidence.entity_id), evidence.prop
            if len(values.get(key, ())) > 1:
                evidence = evidence.model_copy(update={"opinion_state": "contested"})
        output.append(evidence)
    return output

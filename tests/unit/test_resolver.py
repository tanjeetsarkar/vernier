"""Resolve public identifiers and name candidates without erasing contested evidence."""

from omni_bi.investigation.resolver import ResolutionGraph, apply_contradictions, resolve_candidates
from omni_bi.investigation_models import EntityCandidate, ResolutionJudgement, Statement
from omni_bi.models import utcnow
from omni_bi.store.duckdb_entities import block_entity_names


async def test_exact_identifiers_and_person_guard() -> None:
    organization = EntityCandidate(
        id="a",
        primary_name="Apollo Hospitals Ltd",
        country="IN",
        schema_type="Organization",
        identifiers={"cin": "U12345678"},
    )
    other = organization.model_copy(update={"id": "b", "primary_name": "Apollo Hospital"})
    [match] = await resolve_candidates(other, [organization], [], block_entity_names)
    assert match.automatic and match.score == 1
    elsewhere = other.model_copy(update={"country": "GB"})
    assert await resolve_candidates(elsewhere, [organization], [], block_entity_names) == []

    person = EntityCandidate(id="first", schema_type="Person", primary_name="John Smith")
    duplicate = person.model_copy(update={"id": "second"})
    [match] = await resolve_candidates(person, [duplicate], [], block_entity_names)
    assert not match.automatic
    person.identifiers = {"npi": "1234567894"}
    duplicate.identifiers = person.identifiers.copy()
    [bad_check_digit] = await resolve_candidates(person, [duplicate], [], block_entity_names)
    assert not bad_check_digit.automatic
    person.identifiers = {"npi": "1234567893"}
    duplicate.identifiers = person.identifiers.copy()
    [verified] = await resolve_candidates(person, [duplicate], [], block_entity_names)
    assert verified.automatic


def test_negative_resolution_and_contradiction_are_reversible() -> None:
    def judgement(a: str, b: str, positive: bool) -> ResolutionJudgement:
        return ResolutionJudgement(
            entity_a=a,
            entity_b=b,
            decision="POSITIVE" if positive else "NEGATIVE",
            decided_at=utcnow(),
        )

    positive = judgement("a", "b", True)
    negative = judgement("b", "c", False)
    graph = ResolutionGraph([positive, negative])
    assert not graph.can_join("a", "c")
    assert ResolutionGraph([negative]).can_join("a", "c")
    now = utcnow()
    evidence = [
        Statement(
            id=key,
            entity_id=key,
            prop="address",
            value=value,
            source_dataset="registry",
            first_seen=now,
            last_seen=now,
        )
        for key, value in (("a", "4 Oak Street"), ("b", "32 Train Street"))
    ]
    assert [item.opinion_state for item in apply_contradictions(evidence, graph)] == [
        "contested"
    ] * 2
    assert apply_contradictions(evidence, ResolutionGraph([])) == evidence

import pytest

from omni_bi.project_models import DEFAULT_PROJECT_ID
from omni_bi.store.base import ProjectConflictError
from omni_bi.store.sqlite_store import SQLiteStore
from omni_bi.telemetry import domain_source_key


async def test_demotion_threshold_rollback_and_retry_are_project_local(store: SQLiteStore) -> None:
    project = DEFAULT_PROJECT_ID
    other = (await store.create_project()).id
    key = "provider:configured"
    for index in range(4):
        await store.record_source_call(project, key, "*", "blocked", 10, observation_id=f"b{index}")
    [before_five] = await store.list_source_telemetry(project)
    assert not before_five.demoted
    await store.record_source_call(project, key, "*", "success", 20)
    [at_boundary] = await store.list_source_telemetry(project)
    assert (at_boundary.total_calls, at_boundary.blocked_calls, at_boundary.demoted) == (
        5,
        4,
        False,
    )
    assert at_boundary.avg_latency_ms == pytest.approx(12)
    assert at_boundary.reliability_score == pytest.approx(0.45 / 5 + 0.35 / 5)
    assert await store.list_adaptations(project) == []

    for _ in range(2):
        await store.record_source_call(
            project, key, "*", "blocked", 10, observation_id="b4", run_id="run_fixture"
        )
    [demoted] = await store.list_source_telemetry(project)
    assert (demoted.total_calls, demoted.blocked_calls, demoted.demoted) == (6, 5, True)
    [adaptation] = await store.list_adaptations(project)
    assert adaptation.kind == "source_weight"
    assert adaptation.before_json == {"source_key": key, "entity_type": "*", "demoted": False}
    assert adaptation.after_json == {**adaptation.before_json, "demoted": True}
    assert adaptation.evidence_run_ids == ["run_fixture"]
    assert await store.list_source_telemetry(other) == []
    assert await store.review_learning(other, adaptation.id, "rollback") is None

    await store.review_learning(project, adaptation.id, "rollback")
    await store.record_source_call(project, key, "*", "blocked", 10)
    [restored] = await store.list_source_telemetry(project)
    assert (restored.total_calls, restored.blocked_calls, restored.demoted) == (7, 6, False)
    [rolled_back] = await store.list_adaptations(project)
    assert rolled_back.status == "rolled_back"
    with pytest.raises(ProjectConflictError):
        await store.review_learning(project, adaptation.id, "rollback")


async def test_newer_source_transition_prevents_stale_rollback(store: SQLiteStore) -> None:
    project = DEFAULT_PROJECT_ID
    key = "plugin:catalog"
    for _ in range(5):
        await store.record_source_call(project, key, "Organization", "blocked", 2)
    [demotion] = await store.list_adaptations(project)
    for _ in range(2):
        await store.record_source_call(project, key, "Organization", "success", 2)
    recovery, prior = await store.list_adaptations(project)
    assert prior.id == demotion.id
    assert not recovery.after_json["demoted"]
    with pytest.raises(ProjectConflictError, match="no longer current"):
        await store.review_learning(project, demotion.id, "rollback")
    await store.review_learning(project, recovery.id, "rollback")
    [source] = await store.list_source_telemetry(project)
    assert source.demoted and source.total_calls == 7


def test_normalized_domain_keys_omit_sensitive_url_parts() -> None:
    assert domain_source_key("https://BÜCHER.Example.:443/a?api_key=secret#x") == (
        "domain:xn--bcher-kva.example"
    )
    assert domain_source_key("https://user:secret@public.example.com/a") is None
    assert domain_source_key("http://169.254.169.254/latest") is None
    assert domain_source_key("file:///home/private/report.pdf") is None

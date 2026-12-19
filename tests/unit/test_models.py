from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import BaseModel, ValidationError

from omni_bi.models import (
    ApprovalRequest,
    ColumnProfile,
    CreateRunRequest,
    Dataset,
    Decision,
    DecisionOption,
    Document,
    Edge,
    Entity,
    IngestRequest,
    Run,
    RunBudget,
    RunEvent,
    SourceCandidate,
    SourcesPlannedPayload,
    Thread,
    ViewSpec,
    new_id,
)

NOW = datetime(2024, 7, 1, tzinfo=UTC)

SAMPLES: list[BaseModel] = [
    Document(
        id=new_id("doc"),
        source_plugin="rss_news",
        source_uri="https://x.test/a",
        title="t",
        content_md="body",
        content_hash="a" * 64,
        published_at=NOW,
        ingested_at=NOW,
        metadata={"feed": "f"},
    ),
    Dataset(
        id=new_id("ds"),
        name="sales",
        source_plugin="local_dataset",
        source_uri="sales.csv",
        blob_hash="b" * 64,
        row_count=2,
        ingested_at=NOW,
        columns=[
            ColumnProfile(
                name="x", dtype="BIGINT", null_pct=0.0, distinct_count=2, sample_values=[1, 2]
            )
        ],
    ),
    Entity(id=new_id("ent"), name="Acme", entity_type="organization", aliases=["ACME"]),
    Edge(
        id=new_id("edg"),
        source_entity_id="ent_a",
        target_entity_id="ent_b",
        relation="SUPPLIES_TO",
        evidence_doc_id="doc_a",
    ),
    Thread(id=new_id("thr"), title="t", created_at=NOW, updated_at=NOW),
    Run(id=new_id("run"), thread_id="thr_a", prompt="why?", created_at=NOW, updated_at=NOW),
    RunEvent(
        seq=1, run_id="run_a", event_type="step_started", payload={"step_id": "s1"}, created_at=NOW
    ),
    ViewSpec(
        id=new_id("viz"),
        run_id="run_a",
        kind="chart",
        title="c",
        spec={"series": []},
        created_at=NOW,
    ),
    Decision(
        id=new_id("dec"),
        run_id="run_a",
        title="t",
        recommendation="r",
        rationale="why",
        confidence="medium",
        options=[DecisionOption(label="a", pros=["p"], cons=["c"])],
        evidence_ids=["ds_a", "doc_b"],
        created_at=NOW,
    ),
    ApprovalRequest(
        id=new_id("apr"),
        run_id="run_a",
        action_plugin="export_report",
        action_args={"x": 1},
        args_digest="c" * 64,
        reason="export",
        created_at=NOW,
    ),
    SourcesPlannedPayload(
        step_id="s1",
        intents=["quantitative"],
        candidates=[
            SourceCandidate(
                source_id="ds_a", kind="dataset", name="sales", selected=True, reason="matches"
            )
        ],
    ),
]


@pytest.mark.parametrize("model", SAMPLES, ids=lambda m: type(m).__name__)
def test_round_trip(model: BaseModel) -> None:
    restored = type(model).model_validate_json(model.model_dump_json())
    assert restored == model


def test_ids_are_prefixed_and_unique() -> None:
    a, b = new_id("doc"), new_id("doc")
    assert a.startswith("doc_") and a != b


@pytest.mark.parametrize(
    ("model", "payload"),
    [
        (IngestRequest, {"plugin": "web_url", "params": {}, "extra": 1}),
        (CreateRunRequest, {"prompt": ""}),
        (CreateRunRequest, {"prompt": "x", "budget": {"max_steps": 0}}),
        (RunBudget, {"max_steps": 3, "unknown": True}),
    ],
)
def test_requests_are_strict(model: type[BaseModel], payload: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        model.model_validate(payload)


def test_event_type_is_constrained() -> None:
    with pytest.raises(ValidationError):
        RunEvent(seq=1, run_id="r", event_type="raw_trace", payload={}, created_at=NOW)  # type: ignore[arg-type]

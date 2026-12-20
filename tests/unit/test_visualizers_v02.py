"""M9: the five mobile-first view kinds validate their payloads before a view is persisted."""

from __future__ import annotations

from typing import Any, get_args

import pytest
from pydantic import ValidationError

from omni_bi.models import ViewKind
from omni_bi.plugins.protocols import ToolResult
from omni_bi.services import Services
from omni_bi.view_models import ComparisonMatrixSpec, KpiStripSpec

KPI = {"label": "Revenue", "value": "$1.4M"}
MATRIX = {
    "entities": ["Acme", "Beta"],
    "groups": [
        {"group": "Cost", "rows": [{"label": "Rate", "values": [1.2, 1.4], "winner_idx": 0}]}
    ],
}


def test_every_view_kind_has_a_visualizer(services: Services) -> None:
    kinds = {v.kind for v in services.registry.visualizers.values()}
    assert kinds == set(get_args(ViewKind))


def test_kpi_strip_rejects_more_than_six_items() -> None:
    assert len(KpiStripSpec.model_validate({"items": [KPI] * 6}).items) == 6
    with pytest.raises(ValidationError):
        KpiStripSpec.model_validate({"items": [KPI] * 7})


@pytest.mark.parametrize(
    ("values", "winner"),
    [([1.2], None), ([1.2, 1.4, 1.6], None), ([1.2, 1.4], 2)],
    ids=["short-row", "long-row", "winner-out-of-range"],
)
def test_comparison_matrix_requires_symmetric_rows(values: list[float], winner: int | None) -> None:
    ComparisonMatrixSpec.model_validate(MATRIX)
    bad = {"entities": ["Acme", "Beta"], "groups": [{"group": "Cost", "rows": [
        {"label": "Rate", "values": values, "winner_idx": winner}
    ]}]}  # fmt: skip
    with pytest.raises(ValidationError):
        ComparisonMatrixSpec.model_validate(bad)


async def _create(seeded: Services, kind: str, params: dict[str, Any]) -> ToolResult:
    ctx = seeded.context("run_v02")
    tool = seeded.registry.get_callable("create_view")
    assert tool is not None
    payload = {"kind": kind, "title": kind, "params": params}
    return await tool.execute(ctx, tool.InputSchema.model_validate(payload))


async def test_card_list_limits_primary_fields_and_unique_ids(seeded: Services) -> None:
    card = {"id": "a", "title": "Acme", "primary_fields": {"Region": "NE", "Revenue": "$1M"}}
    ok = await _create(seeded, "card_list", {"items": [card]})
    assert ok.ok and ok.view_spec is not None
    assert ok.view_spec.spec["items"][0]["primary_fields"] == card["primary_fields"]

    four = {**card, "primary_fields": {str(i): "x" for i in range(4)}}
    assert not (await _create(seeded, "card_list", {"items": [four]})).ok
    assert not (await _create(seeded, "card_list", {"items": [card, card]})).ok


async def test_ego_explorer_dedupes_neighbors_and_drops_self_links(seeded: Services) -> None:
    neighbor = {"entity_id": "e2", "name": "Port strike", "relation": "affected_by"}
    params = {
        "focal_entity_id": "e1",
        "focal_name": "Acme Logistics",
        "neighbors": [
            {"entity_id": "e3", "name": "Northeast", "relation": "serves"},
            neighbor,
            neighbor,
            {"entity_id": "e1", "name": "Acme Logistics", "relation": "self"},
        ],
    }
    result = await _create(seeded, "ego_explorer", params)
    assert result.ok and result.view_spec is not None
    got = [(n["entity_id"], n["relation"]) for n in result.view_spec.spec["neighbors"]]
    assert got == [("e2", "affected_by"), ("e3", "serves")]


async def test_anomaly_and_matrix_views_round_trip(seeded: Services) -> None:
    anomaly = await _create(
        seeded,
        "anomaly_card",
        {"headline": "Northeast Q3 dip", "explanation": "Port strike", "sparkline": [3, 2, 3]},
    )
    assert anomaly.ok and anomaly.view_spec is not None
    assert anomaly.view_spec.kind == "anomaly_card"
    assert anomaly.view_spec.spec["severity"] == "warning"
    matrix = await _create(seeded, "comparison_matrix", MATRIX)
    assert matrix.ok and matrix.view_spec is not None
    bad = await _create(seeded, "comparison_matrix", {**MATRIX, "entities": ["Acme"]})
    assert not bad.ok and "invalid params" in (bad.error or "")

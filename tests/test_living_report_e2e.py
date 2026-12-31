"""End-to-end 2-turn LivingReport test: v1 synthesis -> v2 incremental patch -> export API."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable

import httpx
import pytest

from omni_bi.api.app import create_app
from omni_bi.harness.llm import MockLLMClient, MockTurn
from omni_bi.services import Services
from tests.conftest import TEST_DIM
from tests.integration.conftest import events_of, runs_of

Install = Callable[[list[MockTurn]], MockLLMClient]


@pytest.fixture
def use_script(seeded: Services) -> Install:
    def install(turns: list[MockTurn]) -> MockLLMClient:
        seeded.llm = MockLLMClient(turns, embedding_dim=TEST_DIM)
        return seeded.llm

    return install


@pytest.fixture
async def client(seeded: Services) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(services=seeded)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            c.app = app  # type: ignore[attr-defined]
            yield c


async def _run_turn(client: httpx.AsyncClient, thread_id: str, prompt: str) -> str:
    resp = await client.post(f"/v1/threads/{thread_id}/runs", json={"prompt": prompt})
    assert resp.status_code == 202, resp.text
    run_id = resp.json()["id"]
    await runs_of(client).wait(run_id)
    return run_id


async def test_two_turn_living_report_preserves_v1_and_exports(
    client: httpx.AsyncClient, use_script: Install
) -> None:
    # Empty project state checks.
    assert (await client.get("/v1/projects/prj_default/report")).status_code == 404
    empty_versions = await client.get("/v1/projects/prj_default/report/versions")
    assert empty_versions.status_code == 200 and empty_versions.json() == []
    assert (await client.get("/v1/projects/prj_missing/report")).status_code == 404

    thread_id = (await client.post("/v1/threads", json={"title": "Q3 Sales"})).json()["id"]

    # Turn 1: SQL query + doc search -> creates multi-block LivingReport v1.
    use_script(
        [
            MockTurn(
                tool_calls=[
                    {
                        "name": "duckdb_sql",
                        "arguments": {
                            "sql": (
                                "SELECT region, SUM(revenue) AS total_rev "
                                "FROM sample_sales GROUP BY region ORDER BY region"
                            )
                        },
                    }
                ]
            ),
            MockTurn(
                content=(
                    "Regional revenue shows clear differences across territories [{{ds:sample_sales}}].\n\n"
                    "## Strengths\n"
                    "- Strong baseline demand outside Northeast [{{ds:sample_sales}}].\n\n"
                    "## Risks\n"
                    "- Northeast revenue risk driven by port delays.\n"
                )
            ),
        ]
    )
    run1_id = await _run_turn(client, thread_id, "Analyze regional sales performance")
    events1 = await events_of(client, run1_id)
    types1 = [e.event_type for e in events1]
    assert "report_patched" in types1
    assert types1.index("view_created") < types1.index("report_patched") < types1.index("run_completed")
    rp1 = next(e.payload for e in events1 if e.event_type == "report_patched")
    assert rp1["version"] == 1
    assert len(rp1["changed_block_ids"]) >= 4

    r1 = (await client.get("/v1/projects/prj_default/report")).json()
    assert r1["version"] == 1
    kinds_v1 = {b["kind"] for b in r1["blocks"]}
    assert {"executive_summary", "kpi_strip", "chart", "pros_cons", "narrative_section"} <= kinds_v1
    v1_exec_md = next(b["payload"]["markdown"] for b in r1["blocks"] if b["block_id"] == "exec_summary")

    # Turn 2: follow-up question -> reconciles in place inside existing blueprint slots (0 duplicates).
    use_script(
        [
            MockTurn(
                content=(
                    "Follow-up review highlights an additional risk: single-supplier concentration "
                    "in Northeast logistics should be hedged."
                )
            )
        ]
    )
    run2_id = await _run_turn(client, thread_id, "What is the biggest supplier concentration risk?")
    events2 = await events_of(client, run2_id)
    rp2 = next(e.payload for e in events2 if e.event_type == "report_patched")
    assert rp2["version"] == 2
    assert "pros_cons" in rp2["changed_block_ids"]
    assert "followup_v2" not in rp2["changed_block_ids"]

    r2 = (await client.get("/v1/projects/prj_default/report")).json()
    assert r2["version"] == 2
    assert len(r2["blocks"]) == len(r1["blocks"])
    by_id = {b["block_id"]: b for b in r2["blocks"]}

    # Untouched v1 blocks remain preserved verbatim with updated_in_version == 1.
    assert by_id["exec_summary"]["updated_in_version"] == 1
    assert by_id["exec_summary"]["payload"]["markdown"] == v1_exec_md
    assert by_id["kpi_strip"]["updated_in_version"] == 1
    assert by_id["primary_chart"]["updated_in_version"] == 1
    assert by_id["key_findings"]["updated_in_version"] == 1

    # Risk follow-up merged in place inside pros_cons at v2 (no duplicate followup_v2 block).
    assert by_id["pros_cons"]["updated_in_version"] == 2
    assert any(
        "single-supplier concentration" in str(c.get("text", ""))
        for c in by_id["pros_cons"]["payload"]["cons"]
    )
    assert "followup_v2" not in by_id

    # Blueprint + Version Diff endpoints return canonical slots and v1->v2 diff.
    bp = (await client.get("/v1/projects/prj_default/report/blueprint")).json()
    assert len(bp["slots"]) >= 4
    diff = (
        await client.get(
            "/v1/projects/prj_default/report/diff",
            params={"from_version": 1, "to_version": 2},
        )
    ).json()
    assert diff["from_version"] == 1 and diff["to_version"] == 2
    assert any(d["slot_id"] == "strengths_and_risks" for d in diff["block_diffs"])

    # Version history and historical snapshot endpoint.
    versions = (await client.get("/v1/projects/prj_default/report/versions")).json()
    assert [v["version"] for v in versions] == [1, 2]
    assert versions[0]["run_id"] == run1_id
    assert versions[1]["run_id"] == run2_id
    assert "pros_cons" in versions[1]["changed_block_ids"]

    hist_v1 = (await client.get("/v1/projects/prj_default/report", params={"version": 1})).json()
    assert hist_v1["version"] == 1
    hist_pros = next(b for b in hist_v1["blocks"] if b["block_id"] == "pros_cons")
    assert all("single-supplier concentration" not in str(c.get("text", "")) for c in hist_pros["payload"]["cons"])

    # Export endpoints (Markdown & HTML).
    md_resp = await client.post(
        "/v1/projects/prj_default/report/export", json={"format": "markdown"}
    )
    assert md_resp.status_code == 200
    assert md_resp.headers["content-type"].startswith("text/markdown")
    assert "attachment;" in md_resp.headers["content-disposition"]
    assert "**Version:** v2" in md_resp.text
    assert "single-supplier concentration" in md_resp.text

    html_resp = await client.post(
        "/v1/projects/prj_default/report/export", json={"format": "html", "version": 1}
    )
    assert html_resp.status_code == 200
    assert html_resp.headers["content-type"].startswith("text/html")
    assert "Version v1" in html_resp.text
    assert "single-supplier concentration" not in html_resp.text

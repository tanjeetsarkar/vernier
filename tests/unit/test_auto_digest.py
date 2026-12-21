"""Auto-digest: instant, deterministic, column-aware digests with zero LLM calls."""

from __future__ import annotations

import time

from omni_bi.harness.llm import ChatResponse, MockLLMClient, MockTurn
from omni_bi.services import Services
from omni_bi.starters import enrich_digests
from omni_bi.view_models import KpiStripSpec
from tests.conftest import FIXTURES, TEST_DIM


async def test_dataset_digest_is_instant_deterministic_and_column_aware(services: Services) -> None:
    llm = services.llm
    assert isinstance(llm, MockLLMClient)
    started = time.perf_counter()
    response = await services.ingest("local_dataset", {"path": str(FIXTURES / "sample_sales.csv")})
    elapsed = time.perf_counter() - started
    assert elapsed < 2.0  # ingest + digest end to end; the digest itself is timed below
    assert llm.calls == []

    [digest] = response.digests
    ds = response.datasets[0]
    assert digest.source_id == ds.id and digest.source_kind == "dataset"
    assert digest.generated_by == "deterministic"
    assert digest.headline.startswith("sample_sales: 96 rows")
    assert any("2024-01-01 to 2024-12-01" in b for b in digest.bullets)
    assert any(b.startswith("Total revenue is") for b in digest.bullets)
    assert any(b.startswith("Top region by revenue:") for b in digest.bullets)

    labels = " ".join(q.label for q in digest.starter_questions)
    assert "revenue" in labels and "region" in labels
    assert "drives" not in labels.lower()
    decision_chip = next(q for q in digest.starter_questions if q.intent_hint == "decision")
    assert "associated with" in decision_chip.label.lower()
    assert all(len(q.label) <= 65 for q in digest.starter_questions)
    assert all("`sample_sales`" in q.prompt for q in digest.starter_questions)

    view = digest.headline_view
    assert view is not None and view.kind == "kpi_strip" and view.source_ids == [ds.id]
    kpis = KpiStripSpec.model_validate(view.spec).items
    assert [k.label for k in kpis] == ["Rows", "Total revenue", "Date span", "Completeness"]
    assert len(kpis[1].sparkline) == 12 and kpis[1].delta_label

    assert await services.store.get_digest(ds.id) == digest


async def test_dataset_digest_builder_under_500ms(services: Services) -> None:
    from omni_bi.digest import dataset_digest

    response = await services.ingest("local_dataset", {"path": str(FIXTURES / "sample_sales.csv")})
    timings = []
    for _ in range(3):  # best of three, so a busy CI machine doesn't flake the budget
        started = time.perf_counter()
        await dataset_digest(services.analytics, response.datasets[0])
        timings.append(time.perf_counter() - started)
    assert min(timings) < 0.5


async def test_document_digest_offers_a_hybrid_question_when_data_exists(
    seeded: Services,
) -> None:
    digests = await seeded.store.list_recent_digests(30)
    docs = [d for d in digests if d.source_kind == "document"]
    assert docs
    first = docs[0]
    assert first.headline_view is None
    assert "words" in first.bullets[0]
    hybrid = [q for q in first.starter_questions if q.intent_hint == "hybrid"]
    assert hybrid and "`sample_sales`" in hybrid[0].prompt


async def test_reingest_replaces_the_digest(services: Services) -> None:
    path = {"path": str(FIXTURES / "sample_sales.csv")}
    first = (await services.ingest("local_dataset", path)).digests[0]
    again = await services.ingest("local_dataset", path)
    assert again.skipped_duplicates == 1
    stored = await services.store.get_digest(first.source_id)
    assert stored is not None and stored.id == again.digests[0].id != first.id


async def test_llm_enrichment_falls_back_on_bad_output(services: Services) -> None:
    response = await services.ingest("local_dataset", {"path": str(FIXTURES / "sample_sales.csv")})
    bad = MockLLMClient([MockTurn(content="not json")], embedding_dim=TEST_DIM)
    assert await enrich_digests(bad, response.digests) == response.digests

    good_reply = {
        "bullets": ["Sales cover all of 2024."],
        "starter_questions": [
            {"label": f"Question {i}", "prompt": f"Prompt {i}", "intent_hint": "analytics"}
            for i in range(4)
        ],
    }

    class Polisher:
        model = "polisher"

        async def chat(self, messages: object, tools: object) -> ChatResponse:
            import json

            return ChatResponse(content=json.dumps(good_reply))

        async def embed(self, texts: list[str]) -> list[list[float]]:
            return [[0.0] for _ in texts]

    [polished] = await enrich_digests(Polisher(), response.digests)
    assert polished.generated_by == "llm"
    assert polished.bullets == ["Sales cover all of 2024."]
    assert polished.headline_view == response.digests[0].headline_view

    class FencedPolisher(Polisher):
        async def chat(self, messages: object, tools: object) -> ChatResponse:
            import json

            return ChatResponse(
                content=(
                    "<think>Check numbers first.</think>\n"
                    f"```JSON\n{json.dumps(good_reply)}\n```\nDone."
                )
            )

    [fenced] = await enrich_digests(FencedPolisher(), response.digests)
    assert fenced.generated_by == "llm"
    assert fenced.bullets == ["Sales cover all of 2024."]


async def test_document_digest_prompts_reference_document_title(seeded: Services) -> None:
    digests = await seeded.store.list_recent_digests(30)
    doc = next(d for d in digests if d.source_kind == "document")
    doc_only = [q for q in doc.starter_questions if q.intent_hint != "hybrid"]
    assert len(doc_only) == 3
    assert all(doc.headline[:40] in q.prompt for q in doc_only)

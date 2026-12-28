"""Tests for v1.1 3-tier `ContextManager` token budgets, cross-thread Tier 1, and compression."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from omni_bi.harness.context_manager import (
    TIER1_MAX_TOKENS,
    TIER2_MAX_TOKENS,
    ContextManager,
    estimate_tokens,
)
from omni_bi.harness.llm import ChatResponse, OpenAILLMClient
from omni_bi.models import Run, new_id, utcnow
from omni_bi.ontology import OntologyEdge, OntologyNode, make_edge_id, make_node_id
from omni_bi.reports import BlockKind, LivingReport, ReportBlock
from omni_bi.services import Services


async def _add_completed_run(
    services: Services,
    thread_id: str,
    prompt: str,
    answer: str,
    *,
    offset_s: int,
) -> Run:
    ts = utcnow() + timedelta(seconds=offset_s)
    run = Run(
        id=new_id("run"),
        thread_id=thread_id,
        project_id="prj_default",
        prompt=prompt,
        status="completed",
        final_answer=answer,
        created_at=ts,
        updated_at=ts,
    )
    await services.store.create_run(run)
    await services.store.update_run(run.id, status="completed", final_answer=answer)
    return run


async def test_new_thread_inherits_tier1_within_budget(services: Services) -> None:
    now = utcnow()
    # Seed LivingReport with lots of blocks/text + 20 OntologyNodes to pressure the 700-token cap.
    blocks = [
        ReportBlock(
            block_id=f"section_{i}",
            kind=BlockKind.NARRATIVE_SECTION,
            title=f"Section {i}: Deep Market Analysis",
            order=i,
            payload={"markdown": "Detailed findings about enterprise adoption and benchmarks. " * 10},
            source_ids=["doc_1"],
            updated_in_version=1,
        )
        for i in range(12)
    ]
    await services.store.save_living_report(
        LivingReport(
            report_id="rpt_ctx_1",
            project_id="prj_default",
            title="Supabase Market Brief",
            subject="Supabase",
            pack_id="software_tech",
            version=2,
            covered_facets=["Overview", "Benchmarks", "Competitors"],
            blocks=blocks,
            updated_at=now,
        )
    )
    subject = OntologyNode(
        node_id=make_node_id("Subject", "Supabase"),
        project_id="prj_default",
        label="Supabase",
        entity_type="Subject",
        mention_count=10,
        updated_at=now,
    )
    nodes = [subject]
    edges: list[OntologyEdge] = []
    for i in range(20):
        n = OntologyNode(
            node_id=make_node_id("Competitor", f"Rival {i:02d}"),
            project_id="prj_default",
            label=f"Rival {i:02d}",
            entity_type="Competitor",
            mention_count=20 - i,
            updated_at=now,
        )
        nodes.append(n)
        edges.append(
            OntologyEdge(
                edge_id=make_edge_id(subject.node_id, "COMPETES_WITH", n.node_id),
                project_id="prj_default",
                source_node_id=subject.node_id,
                target_node_id=n.node_id,
                relation="COMPETES_WITH",
                source_id="doc_1",
                created_at=now,
            )
        )
    await services.store.upsert_ontology_graph("prj_default", nodes, edges)

    # Brand-new thread in the same project still receives full Tier 1 report + ontology state.
    fresh_thread = await services.store.create_thread("Brand New Thread")
    cm = ContextManager(services.store)
    ctx = await cm.build_prompt_context(
        "prj_default",
        fresh_thread.id,
        "How does Supabase compare?",
        turn_evidence="Fresh evidence " * 800,
        max_total_tokens=1_200,
    )
    assert ctx.has_project_intelligence is True
    assert "Supabase Market Brief (v2" in ctx.tier1_project_state
    assert "Covered facets: Overview, Benchmarks, Competitors" in ctx.tier1_project_state
    assert "Supabase [Subject]" in ctx.tier1_project_state
    assert "COMPETES_WITH" in ctx.tier1_project_state
    assert ctx.tier1_tokens <= TIER1_MAX_TOKENS
    assert estimate_tokens(ctx.tier1_project_state) <= TIER1_MAX_TOKENS
    assert ctx.total_tokens <= 1_200


async def test_tier2_budget_and_rolling_compression_every_4_turns(services: Services) -> None:
    thread = await services.store.create_thread("Long Thread")
    cm = ContextManager(services.store)

    # Add 3 turns with huge replies -> Tier 2 stays <= 500 tokens, no compression yet.
    for i in range(1, 4):
        await _add_completed_run(
            services,
            thread.id,
            f"Question {i} about pricing tiers",
            f"Answer {i} " + ("detailed analysis text " * 200),
            offset_s=i,
        )
    assert await cm.maybe_compress_thread_memory("prj_default", thread.id) is None

    ctx3 = await cm.build_prompt_context("prj_default", thread.id, "Q4?")
    assert ctx3.tier2_tokens <= TIER2_MAX_TOKENS
    assert len(ctx3.recent_turns) == 6  # 3 (user, assistant) pairs

    # 4th completed turn triggers compression of turn 1 into thread_memory (<= 120 words).
    await _add_completed_run(
        services,
        thread.id,
        "Question 4 about risks",
        "Answer 4 covers cold-start risks and backups.",
        offset_s=4,
    )
    mem = await cm.maybe_compress_thread_memory("prj_default", thread.id)
    assert mem is not None
    assert mem.summarized_up_to_turn == 1
    assert len(mem.rolling_summary.split()) <= 120
    assert "Question 1" in mem.rolling_summary

    # Re-calling at turn 4 is idempotent.
    assert await cm.maybe_compress_thread_memory("prj_default", thread.id) is None

    ctx4 = await cm.build_prompt_context("prj_default", thread.id, "Q5?")
    assert ctx4.tier2_thread_memory != ""
    assert ctx4.tier2_tokens <= TIER2_MAX_TOKENS
    # Only the last 3 verbatim turns remain (Q2, Q3, Q4).
    user_prompts = [m["content"] for m in ctx4.recent_turns if m["role"] == "user"]
    assert len(user_prompts) == 3
    assert any("Question 4" in p for p in user_prompts)
    assert all("Question 1" not in p for p in user_prompts)


async def test_llm_compression_path_used_for_non_mock_client(services: Services) -> None:
    thread = await services.store.create_thread("LLM Summary Thread")
    for i in range(1, 5):
        await _add_completed_run(
            services, thread.id, f"Turn {i} question", f"Turn {i} factual answer.", offset_s=i
        )

    class _FakeProdLLM(OpenAILLMClient):
        def __init__(self) -> None:
            self.model = "gpt-test"
            self.called = False

        async def chat(
            self,
            messages: list[dict[str, Any]],
            tools: list[dict[str, Any]],
            *,
            temperature: float | None = None,
            response_format: dict[str, Any] | None = None,
            tier: str = "primary",
            max_tokens: int | None = None,
            extra_body: dict[str, Any] | None = None,
        ) -> ChatResponse:
            _ = (messages, tools, temperature, response_format, tier, max_tokens, extra_body)
            self.called = True
            return ChatResponse(content="Concise LLM summary capturing Turn 1 key metrics.")

    fake_llm = _FakeProdLLM()
    cm = ContextManager(services.store, llm=fake_llm)
    mem = await cm.maybe_compress_thread_memory("prj_default", thread.id)
    assert fake_llm.called is True
    assert mem is not None
    assert mem.rolling_summary == "Concise LLM summary capturing Turn 1 key metrics."


async def test_empty_project_context_is_clean(services: Services) -> None:
    thread = await services.store.create_thread("Empty")
    cm = ContextManager(services.store)
    ctx = await cm.build_prompt_context("prj_default", thread.id, "Hello?")
    assert ctx.has_project_intelligence is False
    assert ctx.tier1_project_state == ""
    assert ctx.tier2_thread_memory == ""
    assert ctx.recent_turns == []
    assert ctx.total_tokens == 0

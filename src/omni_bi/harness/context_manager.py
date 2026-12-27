"""3-tier fixed-budget persistent context manager for small-model-safe multi-turn continuity.

Tier 1 (<= 700 approx tokens): Project Intelligence State (LivingReport outline, covered facets,
    top 15 ontology entities + key edges, active DuckDB tables). Persists across ALL threads.
Tier 2 (<= 500 approx tokens): Rolling thread summary (compressed every 4th completed turn into
    <= 120 words) plus the last 3 verbatim (user, assistant) pairs.
Tier 3 (dynamic): Turn-scoped evidence capped by remaining `max_total_tokens` budget.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Sequence

from pydantic import BaseModel, Field

from omni_bi.harness.llm import LLMClient, MockLLMClient, chat_with_options
from omni_bi.models import Run, ThreadMemory, utcnow
from omni_bi.ontology.resolver import rank_subgraph
from omni_bi.store.base import MetadataStore
from omni_bi.telemetry_usage import record_scoped_llm_usage

log = logging.getLogger(__name__)

TIER1_MAX_TOKENS = 700
TIER2_MAX_TOKENS = 500
TOP_ONTOLOGY_NODES = 15
RECENT_VERBATIM_TURNS = 3
COMPRESS_EVERY_TURNS = 4
SUMMARY_MAX_WORDS = 120
DEFAULT_MAX_TOTAL_TOKENS = 4_000


def estimate_tokens(text: str) -> int:
    """Fast dependency-free token approximation matching `MockLLMClient` (~4 chars/token)."""
    return (len(text) + 3) // 4 if text else 0


def truncate_to_tokens(text: str, max_tokens: int) -> str:
    """Truncate `text` so `estimate_tokens(result) <= max_tokens`."""
    if max_tokens <= 0 or not text:
        return ""
    if estimate_tokens(text) <= max_tokens:
        return text
    max_chars = max_tokens * 4
    if max_chars <= 3:
        return text[:max_chars]
    return text[: max_chars - 3].rstrip() + "..."


def _one_line(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _cap_words(text: str, max_words: int = SUMMARY_MAX_WORDS) -> str:
    words = text.split()
    if len(words) <= max_words:
        return " ".join(words)
    return " ".join(words[:max_words])


def _deterministic_summary(runs: Sequence[Run], existing_summary: str) -> str:
    parts: list[str] = []
    if existing_summary.strip():
        parts.append(existing_summary.strip())
    for idx, run in enumerate(runs, start=1):
        q = _one_line(run.prompt)[:100]
        a_first = _one_line((run.final_answer or "").split("\n\n", 1)[0])[:180]
        parts.append(f"Turn {idx}: Asked '{q}' -> {a_first}")
    return _cap_words(" ".join(parts), SUMMARY_MAX_WORDS)


class PromptContext(BaseModel):
    tier1_project_state: str = ""
    tier1_tokens: int = 0
    tier2_thread_memory: str = ""
    tier2_tokens: int = 0
    recent_turns: list[dict[str, str]] = Field(default_factory=list)
    tier3_evidence: str = ""
    tier3_tokens: int = 0
    total_tokens: int = 0
    has_project_intelligence: bool = False


class ContextManager:
    """Assembles bounded 3-tier prompt context and manages rolling thread memory compression."""

    def __init__(
        self,
        store: MetadataStore,
        *,
        llm: LLMClient | None = None,
        tier1_max_tokens: int = TIER1_MAX_TOKENS,
        tier2_max_tokens: int = TIER2_MAX_TOKENS,
        recent_turns: int = RECENT_VERBATIM_TURNS,
        compress_every: int = COMPRESS_EVERY_TURNS,
    ) -> None:
        self.store = store
        self.llm = llm
        self.tier1_max_tokens = max(1, tier1_max_tokens)
        self.tier2_max_tokens = max(1, tier2_max_tokens)
        self.recent_turns = max(1, recent_turns)
        self.compress_every = max(2, compress_every)

    async def build_prompt_context(
        self,
        project_id: str,
        thread_id: str,
        user_query: str,
        *,
        turn_evidence: str = "",
        max_total_tokens: int = DEFAULT_MAX_TOTAL_TOKENS,
    ) -> PromptContext:
        """Build Tier 1 (project), Tier 2 (thread), and Tier 3 (turn) context within budgets."""
        _ = user_query
        tier1, has_intel = await self._build_tier1(project_id)
        tier1 = truncate_to_tokens(tier1, self.tier1_max_tokens)
        t1_tokens = estimate_tokens(tier1)

        summary_text, recent_msgs = await self._build_tier2(thread_id)
        t2_tokens = estimate_tokens(summary_text) + sum(
            estimate_tokens(m["content"]) for m in recent_msgs
        )

        remaining = max(0, max_total_tokens - t1_tokens - t2_tokens)
        tier3 = truncate_to_tokens(turn_evidence, remaining)
        t3_tokens = estimate_tokens(tier3)

        return PromptContext(
            tier1_project_state=tier1,
            tier1_tokens=t1_tokens,
            tier2_thread_memory=summary_text,
            tier2_tokens=t2_tokens,
            recent_turns=recent_msgs,
            tier3_evidence=tier3,
            tier3_tokens=t3_tokens,
            total_tokens=t1_tokens + t2_tokens + t3_tokens,
            has_project_intelligence=has_intel,
        )

    async def build_tier1(self, project_id: str) -> tuple[str, bool]:
        """Build the bounded Tier-1 project intelligence snapshot text and availability flag."""
        text, has_intel = await self._build_tier1(project_id)
        return truncate_to_tokens(text, self.tier1_max_tokens), has_intel

    async def _build_tier1(self, project_id: str) -> tuple[str, bool]:
        report = await self.store.get_latest_report(project_id)
        nodes = await self.store.list_ontology_nodes(project_id)
        edges = await self.store.list_ontology_edges(project_id) if nodes else []
        datasets = await self.store.list_datasets(project_id=project_id)

        has_intel = report is not None or bool(nodes)
        sections: list[str] = ["PROJECT INTELLIGENCE STATE:"]

        if report is not None:
            outline = [f"Active report: {report.title} (v{report.version}, pack={report.pack_id})"]
            if report.covered_facets:
                outline.append(f"Covered facets: {', '.join(report.covered_facets)}")
            for block in sorted(report.blocks, key=lambda b: b.order):
                summary = _one_line(
                    str(
                        block.payload.get("markdown")
                        or block.payload.get("summary")
                        or block.payload.get("text")
                        or ""
                    )
                )[:90]
                suffix = f" — {summary}" if summary else ""
                outline.append(f"- {block.block_id}: {block.title}{suffix}")
            sections.append("\n".join(outline))

        if nodes:
            top_nodes, top_edges, _ = rank_subgraph(nodes, edges, limit=TOP_ONTOLOGY_NODES)
            labels_by_id = {n.node_id: n.label for n in top_nodes}
            node_line = ", ".join(f"{n.label} [{n.entity_type}]" for n in top_nodes)
            onto_lines = [f"Top entities ({len(top_nodes)} of {len(nodes)}): {node_line}"]
            if top_edges:
                edge_snippets = [
                    f"{labels_by_id.get(e.source_node_id, e.source_node_id)} "
                    f"--{e.relation}--> {labels_by_id.get(e.target_node_id, e.target_node_id)}"
                    for e in top_edges[:12]
                ]
                onto_lines.append("Key relations: " + "; ".join(edge_snippets))
            sections.append("\n".join(onto_lines))

        if datasets:
            names = ", ".join(sorted(d.name for d in datasets))
            sections.append(f"Active DuckDB tables: {names}")

        if len(sections) == 1:
            return "", False
        return "\n\n".join(sections), has_intel

    async def _build_tier2(self, thread_id: str) -> tuple[str, list[dict[str, str]]]:
        mem = await self.store.get_thread_memory(thread_id)
        runs = await self.store.list_runs(thread_id)
        done = [r for r in runs if r.status == "completed" and r.final_answer]
        tail = done[-self.recent_turns :]

        summary_raw = mem.rolling_summary.strip() if mem is not None else ""
        # Reserve room for rolling summary (up to 40% of Tier 2 budget when present).
        summary_budget = int(self.tier2_max_tokens * 0.4) if summary_raw else 0
        summary_text = truncate_to_tokens(summary_raw, summary_budget) if summary_raw else ""
        remaining_tokens = max(0, self.tier2_max_tokens - estimate_tokens(summary_text))

        if not tail or remaining_tokens <= 0:
            return summary_text, []

        per_turn_budget = max(1, remaining_tokens // len(tail))
        recent_msgs: list[dict[str, str]] = []
        used = 0
        for run in tail:
            if used >= remaining_tokens:
                break
            user_budget = max(1, min(per_turn_budget // 3, remaining_tokens - used))
            user_text = truncate_to_tokens(run.prompt, user_budget)
            used += estimate_tokens(user_text)
            if used >= remaining_tokens:
                recent_msgs.append({"role": "user", "content": user_text})
                break
            assistant_budget = max(
                1, min(per_turn_budget - estimate_tokens(user_text), remaining_tokens - used)
            )
            assistant_text = truncate_to_tokens(run.final_answer or "", assistant_budget)
            used += estimate_tokens(assistant_text)
            recent_msgs.append({"role": "user", "content": user_text})
            recent_msgs.append({"role": "assistant", "content": assistant_text})

        return summary_text, recent_msgs

    async def maybe_compress_thread_memory(
        self,
        project_id: str,
        thread_id: str,
        *,
        llm: LLMClient | None = None,
    ) -> ThreadMemory | None:
        """Compress turns `1..N-3` into a <=120-word rolling summary every 4th completed turn."""
        runs = await self.store.list_runs(thread_id)
        done = [r for r in runs if r.status == "completed" and r.final_answer]
        total = len(done)
        older_count = total - self.recent_turns
        if older_count <= 0 or total % self.compress_every != 0:
            return None

        existing = await self.store.get_thread_memory(thread_id)
        if existing is not None and existing.summarized_up_to_turn >= older_count:
            return None

        to_summarize = done[:older_count]
        start_idx = existing.summarized_up_to_turn if existing is not None else 0
        new_slice = to_summarize[start_idx:]
        prior_summary = existing.rolling_summary if existing is not None else ""

        active_llm = llm if llm is not None else self.llm
        summary: str | None = None
        if active_llm is not None and not isinstance(active_llm, MockLLMClient):
            summary = await self._llm_compress(active_llm, prior_summary, new_slice)
        if not summary:
            summary = _deterministic_summary(new_slice or to_summarize, prior_summary)

        memory = ThreadMemory(
            thread_id=thread_id,
            project_id=project_id,
            rolling_summary=_cap_words(summary, SUMMARY_MAX_WORDS),
            summarized_up_to_turn=older_count,
            updated_at=utcnow(),
        )
        return await self.store.upsert_thread_memory(memory)

    @staticmethod
    async def _llm_compress(
        llm: LLMClient, prior_summary: str, runs: Sequence[Run]
    ) -> str | None:
        transcript = "\n\n".join(
            f"User: {_one_line(r.prompt)[:300]}\nAssistant: {_one_line(r.final_answer or '')[:600]}"
            for r in runs
        )
        messages = [
            {
                "role": "system",
                "content": (
                    "Update the rolling factual conversation summary in at most 120 words. "
                    "Keep key entities, numbers, decisions, and open caveats. No fluff."
                ),
            },
            {
                "role": "user",
                "content": (
                    f"Existing summary:\n{prior_summary or '(none)'}\n\n"
                    f"New completed turns:\n{transcript}"
                ),
            },
        ]
        try:
            started = time.monotonic()
            response = await chat_with_options(
                llm, messages, [], temperature=0.1, tier="fast"
            )
            fast_model = getattr(llm, "fast_model", None) or llm.model
            await record_scoped_llm_usage(
                model=str(fast_model),
                tier="fast",
                prompt_tokens=response.prompt_tokens,
                completion_tokens=response.completion_tokens,
                latency_ms=int((time.monotonic() - started) * 1000),
                metadata={"purpose": "thread_compress"},
            )
            text = (response.content or "").strip()
            return _cap_words(text, SUMMARY_MAX_WORDS) if text else None
        except Exception as exc:
            log.warning("LLM thread memory compression fell back (%s)", type(exc).__name__)
            return None

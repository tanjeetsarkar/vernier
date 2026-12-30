"""Pillar 2: Frozen-prefix 6-slot ContextManager maximizing provider prompt-cache hits."""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from typing import Any

from vernier_harness.memory import FrozenMemorySnapshot
from vernier_harness.pg_store import SkillIndexEntry
from vernier_harness.prompts import (
    LAYER_0_CONSTITUTION,
    format_blueprint_layer,
    render_layer1_workspace,
    render_layer3_skills,
    render_layer4_dynamic,
)

DEFAULT_ANALYST_RULES = LAYER_0_CONSTITUTION


def estimate_tokens(text: str) -> int:
    return (len(text) + 3) // 4 if text else 0


def truncate_to_tokens(text: str, max_tokens: int) -> str:
    if max_tokens <= 0 or not text:
        return ""
    if estimate_tokens(text) <= max_tokens:
        return text
    max_chars = max_tokens * 4
    return text[: max(0, max_chars - 3)].rstrip() + "..." if max_chars > 3 else text[:max_chars]


def prefix_sha256(system_message_content: str) -> str:
    return hashlib.sha256(system_message_content.encode("utf-8")).hexdigest()


def render_skill_catalog(skills: Sequence[SkillIndexEntry]) -> str:
    if not skills:
        return "ACTIVE SKILL CATALOG (Level-0): none installed."
    lines = ["ACTIVE SKILL CATALOG (Level-0):"]
    for skill in skills:
        desc = " ".join(skill.description.split())[:200]
        lines.append(f"- {skill.skill_id}: {desc}")
    return "\n".join(lines)


class HarnessContextManager:
    """Assembles exact cache-friendly message slots: frozen prefix -> project -> thread -> turn."""

    def __init__(
        self,
        *,
        planner_rules: str | None = None,
        tier1_max_tokens: int = 700,
        tier2_max_tokens: int = 500,
        max_context_tokens: int = 12_000,
    ) -> None:
        constitution = LAYER_0_CONSTITUTION.rstrip()
        extra = (planner_rules or "").strip()
        if extra and extra != constitution:
            self.planner_rules = f"{constitution}\n\n=== ADDITIONAL WORKSPACE RULES ===\n{extra}"
        else:
            self.planner_rules = constitution
        self.tier1_max_tokens = tier1_max_tokens
        self.tier2_max_tokens = tier2_max_tokens
        self.max_context_tokens = max_context_tokens

    def render_l0_skills(self, skills: Sequence[SkillIndexEntry]) -> str:
        if not skills:
            return "none installed."
        lines: list[str] = []
        for skill in skills:
            tier = "tier_b" if (skill.has_scripts or skill.has_hooks) else "tier_a"
            desc = " ".join(skill.description.split())[:200]
            lines.append(f"- {skill.skill_id} [{tier}]: {desc}")
        return "\n".join(lines)

    def build_frozen_prefix(
        self,
        memory: FrozenMemorySnapshot,
        skills: Sequence[SkillIndexEntry],
    ) -> str:
        """Legacy helper: returns stable Layers 0+memory+L0 skills block for older unit tests."""
        return "\n\n".join(
            [
                self.planner_rules,
                memory.render(),
                render_skill_catalog(skills),
            ]
        )

    def compile_system_messages(
        self,
        *,
        project_id: str,
        project_name: str = "",
        deployment_mode: str = "self_hosted",
        datasets: Sequence[dict[str, Any]] = (),
        documents: Sequence[dict[str, Any]] = (),
        semantic_metrics_md: str = "",
        blueprint: dict[str, Any] | None = None,
        report_outline: dict[str, Any] | None = None,
        active_pack: dict[str, Any] | None = None,
        skills: Sequence[SkillIndexEntry] = (),
        frozen_memory: FrozenMemorySnapshot | None = None,
        active_model_id: str = "default",
        context_window: int = 128_000,
        supports_vision: bool = False,
        max_steps: int = 25,
        max_tool_calls: int = 40,
        max_tokens_per_run: int = 120_000,
        wall_clock_seconds: int = 600,
        web_search_enabled: bool = False,
        current_utc_iso: str | None = None,
    ) -> list[dict[str, Any]]:
        """Compile the v2.1 5-layer system prompt with a cache breakpoint after Layer 2.

        - Slot 0 (cacheable, byte-identical across steps): Layer 0 + Layer 1 + Layer 2
        - Slot 1 (progressive disclosure + dynamic tail): Layer 3 + Layer 4
        """
        layer0 = self.planner_rules
        layer1 = render_layer1_workspace(
            project_id=project_id,
            project_name=project_name,
            deployment_mode=deployment_mode,
            current_utc_iso=current_utc_iso,
            datasets=datasets,
            documents=documents,
            semantic_metrics_md=semantic_metrics_md,
        )
        layer2 = format_blueprint_layer(blueprint, report_outline)
        layer3 = render_layer3_skills(
            active_pack=active_pack,
            l0_skills_catalog_md=self.render_l0_skills(skills),
        )
        user_md = frozen_memory.user_content if frozen_memory is not None else ""
        mem_md = frozen_memory.project_content if frozen_memory is not None else ""
        layer4 = render_layer4_dynamic(
            user_md_content=user_md,
            memory_md_content=mem_md,
            active_model_id=active_model_id,
            context_window=context_window,
            supports_vision=supports_vision,
            max_steps=max_steps,
            max_tool_calls=max_tool_calls,
            max_tokens_per_run=max_tokens_per_run,
            wall_clock_seconds=wall_clock_seconds,
            web_search_enabled=web_search_enabled,
        )
        return [
            {
                "role": "system",
                "content": "\n\n".join([layer0, layer1, layer2]),
                "_cache_breakpoint": True,
            },
            {
                "role": "system",
                "content": "\n\n".join([layer3, layer4]),
            },
        ]

    def build_opening_messages(
        self,
        *,
        frozen_memory: FrozenMemorySnapshot,
        skills: Sequence[SkillIndexEntry],
        project_state_text: str,
        thread_summary: str,
        recent_turns: Sequence[dict[str, str]],
        user_prompt: str,
        project_id: str | None = None,
        project_name: str = "",
        deployment_mode: str = "self_hosted",
        datasets: Sequence[dict[str, Any]] = (),
        documents: Sequence[dict[str, Any]] = (),
        semantic_metrics_md: str = "",
        blueprint: dict[str, Any] | None = None,
        report_outline: dict[str, Any] | None = None,
        active_pack: dict[str, Any] | None = None,
        active_model_id: str = "default",
        context_window: int = 128_000,
        supports_vision: bool = False,
        max_steps: int = 25,
        max_tool_calls: int = 40,
        max_tokens_per_run: int = 120_000,
        wall_clock_seconds: int = 600,
        web_search_enabled: bool = False,
        current_utc_iso: str | None = None,
    ) -> list[dict[str, Any]]:
        if project_id is not None:
            messages = self.compile_system_messages(
                project_id=project_id,
                project_name=project_name,
                deployment_mode=deployment_mode,
                datasets=datasets,
                documents=documents,
                semantic_metrics_md=semantic_metrics_md,
                blueprint=blueprint,
                report_outline=report_outline,
                active_pack=active_pack,
                skills=skills,
                frozen_memory=frozen_memory,
                active_model_id=active_model_id,
                context_window=context_window,
                supports_vision=supports_vision,
                max_steps=max_steps,
                max_tool_calls=max_tool_calls,
                max_tokens_per_run=max_tokens_per_run,
                wall_clock_seconds=wall_clock_seconds,
                web_search_enabled=web_search_enabled,
                current_utc_iso=current_utc_iso,
            )
        else:
            frozen_prefix = self.build_frozen_prefix(frozen_memory, skills)
            messages = [{"role": "system", "content": frozen_prefix, "_cache_breakpoint": True}]

        tier1 = truncate_to_tokens(project_state_text.strip(), self.tier1_max_tokens)
        if tier1:
            messages.append({"role": "system", "content": tier1})

        tier2_parts: list[str] = []
        if thread_summary.strip():
            tier2_parts.append(f"THREAD SUMMARY:\n{thread_summary.strip()}")
        if recent_turns:
            rendered = "\n".join(
                f"{t['role'].capitalize()}: {t['content']}" for t in recent_turns
            )
            tier2_parts.append(f"RECENT TURNS:\n{rendered}")
        tier2 = truncate_to_tokens("\n\n".join(tier2_parts), self.tier2_max_tokens)
        if tier2:
            messages.append({"role": "system", "content": tier2})

        messages.append({"role": "user", "content": user_prompt})
        return messages

    def prune_messages(self, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Drop oldest tool/assistant pairs only if over budget, never touching `messages[0]`."""
        if not messages:
            return messages
        total = sum(estimate_tokens(str(m.get("content") or "")) for m in messages)
        if total <= self.max_context_tokens:
            return messages
        # Preserve leading system slots + initial user message.
        fixed_end = 1
        for i in range(1, len(messages)):
            if messages[i].get("role") == "system":
                fixed_end = i + 1
            else:
                break
        if fixed_end < len(messages) and messages[fixed_end].get("role") == "user":
            fixed_end += 1
        head = list(messages[:fixed_end])
        tail = list(messages[fixed_end:])
        while tail and sum(estimate_tokens(str(m.get("content") or "")) for m in head + tail) > self.max_context_tokens:
            tail.pop(0)
            while tail and tail[0].get("role") == "tool":
                tail.pop(0)
        return head + tail

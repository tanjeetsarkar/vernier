"""Executes one tool/action call as a visible, timed step and folds its result into run state.

The dispatcher is the only place that turns plugin output into public events. It shows only
the plugin's allowlisted `describe_call()` details and the result's `summary`/`details`, all
redacted; raw rows, page text, and prompts stay in the model transcript, never in events.
"""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any

from pydantic import BaseModel, ValidationError

from omni_bi.harness.events import EventBus, StepRecorder
from omni_bi.harness.prompts import PLAN_HEADER, tool_message
from omni_bi.harness.provenance import ProvenanceCollector
from omni_bi.models import (
    ActivityDetail,
    ExecutionProvenance,
    StepKind,
    ToolCallPayload,
    ToolResultPayload,
)
from omni_bi.plugins.protocols import Action, PluginContext, Tool, ToolResult
from omni_bi.plugins.registry import PluginRegistry
from omni_bi.plugins.tools.record_decision import record_decision_source_yield
from omni_bi.redact import redact_text
from omni_bi.store.base import MetadataStore

EVIDENCE_ID_RE = re.compile(r"\b(?:doc|ds|viz|dec)_[0-9a-f]{32}\b")
_URL_RE = re.compile(r"https?://[^\s<>\"')\]]+")


class CallError(ValueError):
    """The model requested an unknown tool or sent arguments that fail validation."""


class ToolDispatcher:
    def __init__(
        self,
        registry: PluginRegistry,
        store: MetadataStore,
        bus: EventBus,
        ctx: PluginContext,
        timeout_seconds: float,
        provenance: ExecutionProvenance | None = None,
    ) -> None:
        self.registry = registry
        self.store = store
        self.bus = bus
        self.ctx = ctx
        self.timeout_seconds = timeout_seconds
        self.run_id = ctx.run_id or ""
        self.recorder = StepRecorder(bus, self.run_id)
        self.provenance = ProvenanceCollector(store, provenance, project_id=ctx.project_id)

    def resolve(
        self, name: str, arguments: str, offered: set[str]
    ) -> tuple[Tool | Action, BaseModel]:
        plugin = self.registry.get_callable(name)
        if plugin is None or name not in offered:
            raise CallError(f"unknown or unavailable tool {name!r}")
        try:
            raw = json.loads(arguments or "{}")
            return plugin, plugin.InputSchema.model_validate(raw)
        except (json.JSONDecodeError, ValidationError) as exc:
            raise CallError(f"invalid arguments for {name}: {redact_text(str(exc), 300)}") from exc

    def call_details(
        self, name: str, plugin: Any, params: BaseModel | None
    ) -> list[ActivityDetail]:
        if self.registry.origin_of(name) == "mcp":
            return [ActivityDetail(label="Details", value="details omitted (external MCP tool)")]
        describe = getattr(plugin, "describe_call", None)
        raw: object = describe(params) if callable(describe) and params else []
        items: list[object] = list(raw) if isinstance(raw, list) else []  # pyright: ignore[reportUnknownArgumentType]
        return [
            ActivityDetail(label=d.label[:80], value=redact_text(d.value, 600))
            for d in items
            if isinstance(d, ActivityDetail)
        ]

    async def report_error(self, call_id: str, name: str, error: str) -> dict[str, Any]:
        """Show a rejected call (unknown tool, bad args, budget) as a failed step."""
        async with self.recorder.step("tool", f"Calling {name[:60]}") as step:
            await self.bus.publish(
                self.run_id,
                "tool_call",
                ToolCallPayload(step_id=step.id, tool=name[:60], label=step.label),
            )
            await self.bus.publish(
                self.run_id,
                "tool_result",
                ToolResultPayload(
                    step_id=step.id, tool=name[:60], ok=False, summary=redact_text(error, 300)
                ),
            )
            step.status, step.summary = "error", redact_text(error, 300)
        return tool_message(call_id, name, ToolResult(ok=False, error=error))

    async def execute(
        self,
        call_id: str,
        name: str,
        plugin: Tool | Action,
        params: BaseModel,
        kind: StepKind = "tool",
    ) -> dict[str, Any]:
        label = getattr(plugin, "activity_label", None) or f"Running {name}"
        async with self.recorder.step(kind, label) as step:
            await self.bus.publish(
                self.run_id,
                "tool_call",
                ToolCallPayload(
                    step_id=step.id,
                    tool=name,
                    label=label,
                    details=self.call_details(name, plugin, params),
                ),
            )
            try:
                result = await asyncio.wait_for(
                    plugin.execute(self.ctx, params), self.timeout_seconds
                )
            except TimeoutError:
                result = ToolResult(
                    ok=False,
                    error=f"timed out after {self.timeout_seconds:g}s",
                    summary="Timed out",
                )
            except Exception as exc:
                result = ToolResult(
                    ok=False,
                    error=redact_text(f"{type(exc).__name__}: {exc}", 300),
                    summary="Tool failed",
                )
            message = tool_message(call_id, name, result)
            await self.provenance.observe(name, params, result)
            await self.absorb(result, message)
            summary = redact_text(
                result.summary or ("Done" if result.ok else result.error or "Failed"), 300
            )
            details = [
                ActivityDetail(label=d.label[:80], value=redact_text(d.value, 600))
                for d in result.details
            ]
            await self.bus.publish(
                self.run_id,
                "tool_result",
                ToolResultPayload(
                    step_id=step.id,
                    tool=name,
                    ok=result.ok,
                    summary=summary,
                    details=details,
                    citations=result.citations,
                    sql_failure=result.sql_failure if name == "duckdb_sql" else None,
                ).model_dump(exclude_none=True),
            )
            step.status = "skipped" if result.skipped else ("ok" if result.ok else "error")
            step.summary = summary
        return message

    async def absorb(self, result: ToolResult, message: dict[str, Any]) -> None:
        if result.view_spec is not None:
            view = result.view_spec
            view = view.model_copy(
                update={"provenance": await self.provenance.for_view(view.source_ids)}
            )
            await self.store.add_view(view)
            await self.bus.publish(self.run_id, "view_spec", view)
        if result.decision is not None:
            await self.store.add_decision(result.decision)
            await record_decision_source_yield(self.ctx, result.decision)
            await self.bus.publish(
                self.run_id,
                "decision_created",
                {
                    "decision_id": result.decision.id,
                    "title": result.decision.title,
                    "confidence": result.decision.confidence,
                    "evidence_ids": result.decision.evidence_ids,
                },
            )
        self.ctx.observed_ids |= set(EVIDENCE_ID_RE.findall(message["content"]))
        self.ctx.observed_urls |= {u for u in result.leads if u.startswith(("http://", "https://"))}


def rebuild_observed(ctx: PluginContext, messages: list[dict[str, Any]]) -> None:
    """Restore observed evidence after a resume: IDs the model saw and URLs it may fetch."""
    for msg in messages:
        content = str(msg.get("content") or "")
        role = msg.get("role")
        if role in ("system", "tool"):
            ctx.observed_ids |= set(EVIDENCE_ID_RE.findall(content))
        if role == "user":
            ctx.observed_urls |= set(_URL_RE.findall(content))
        if role == "tool" and content.startswith("{"):
            ctx.observed_urls |= set(json.loads(content).get("leads") or [])
        if role == "system" and content.startswith(PLAN_HEADER) and "```json\n" in content:
            plan = json.loads(content.split("```json\n", 1)[1].rsplit("\n```", 1)[0])
            ctx.observed_urls |= {
                lead["url"] for lead in plan.get("web_leads", []) if lead.get("url")
            }

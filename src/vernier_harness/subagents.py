"""Bounded plugin subagent execution (`max_depth=1`) with PermissionGate and budget tracking."""

from __future__ import annotations

import json
import time
from typing import Any

from vernier_contracts.jobs import RunJob
from vernier_contracts.rpc import InternalToolRequest, InternalToolSpec
from vernier_contracts.skills import SubagentSpec
from vernier_harness.llm import HarnessLLMClient
from vernier_harness.permission import PermissionGate
from vernier_harness.pg_store import HarnessPgStore
from vernier_harness.tools import CoreRpcClient


def _to_schema(spec: InternalToolSpec) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": spec.name,
            "description": spec.description,
            "parameters": spec.parameters,
        },
    }


async def run_plugin_subagent(
    *,
    spec: SubagentSpec,
    task: str,
    job: RunJob,
    depth: int,
    gate: PermissionGate,
    llm: HarnessLLMClient,
    pg: HarnessPgStore,
    rpc: CoreRpcClient,
    remaining_steps: int,
    remaining_tool_calls: int,
    remaining_tokens: int,
) -> tuple[dict[str, Any], int, int]:
    """Run one bounded subagent task. Returns `(tool_result, tool_calls_used, tokens_used)`."""
    if depth >= 1:
        return (
            {"ok": False, "error": "recursive subagent delegation forbidden (max_depth=1)"},
            0,
            0,
        )
    if not task.strip():
        return {"ok": False, "error": "subagent task must not be empty"}, 0, 0
    if remaining_steps <= 0 or remaining_tokens <= 0:
        return {"ok": False, "error": "budget_exceeded: no remaining subagent budget"}, 0, 0

    parent_tools = gate.active_skill_allowed_tools
    if spec.allowed_tools and parent_tools is not None:
        effective_tools: set[str] | None = set(spec.allowed_tools) & parent_tools
    elif spec.allowed_tools:
        effective_tools = set(spec.allowed_tools)
    else:
        effective_tools = set(parent_tools) if parent_tools is not None else None

    tool_specs = await rpc.list_tools()
    child_tools_schema = [
        _to_schema(t)
        for t in tool_specs
        if t.category == "tool" and (effective_tools is None or t.name in effective_tools)
    ]

    messages: list[dict[str, Any]] = [
        {"role": "system", "content": spec.system_prompt_md or f"Subagent {spec.name}."},
        {"role": "user", "content": task.strip()},
    ]
    used_calls = 0
    used_tokens = 0
    summary = ""
    max_child_steps = min(6, remaining_steps)

    for _ in range(max_child_steps):
        if used_tokens >= remaining_tokens:
            summary = "Subagent stopped: token budget reached."
            break
        t0 = time.monotonic()
        resp = await llm.chat(messages, child_tools_schema, tier="fast")
        latency_ms = int((time.monotonic() - t0) * 1000)
        used_tokens += resp.total_tokens
        await pg.record_llm_usage(
            project_id=job.project_id,
            user_id=job.user_id,
            run_id=job.run_id,
            model=llm.model,
            tier="fast",
            prompt_tokens=resp.prompt_tokens,
            completion_tokens=resp.completion_tokens,
            latency_ms=latency_ms,
        )
        if not resp.tool_calls:
            summary = resp.content or ""
            break
        messages.append(
            {
                "role": "assistant",
                "content": resp.content,
                "tool_calls": [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {"name": tc.name, "arguments": tc.arguments},
                    }
                    for tc in resp.tool_calls
                ],
            }
        )
        for tc in resp.tool_calls:
            if used_calls >= remaining_tool_calls:
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "content": json.dumps(
                            {"tool": tc.name, "ok": False, "error": "budget_exceeded: max_tool_calls"}
                        ),
                    }
                )
                continue
            used_calls += 1
            if effective_tools is not None and tc.name not in effective_tools:
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "content": json.dumps(
                            {"tool": tc.name, "ok": False, "error": "tool not allowed for subagent"}
                        ),
                    }
                )
                continue
            try:
                sub_args = json.loads(tc.arguments or "{}")
                if not isinstance(sub_args, dict):
                    raise ValueError("arguments must be a JSON object")
            except (json.JSONDecodeError, ValueError) as exc:
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "content": json.dumps({"tool": tc.name, "ok": False, "error": str(exc)}),
                    }
                )
                continue
            decision = gate.evaluate(tc.name, sub_args)
            if decision.decision != "ALLOW":
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "content": json.dumps(
                            {"tool": tc.name, "ok": False, "error": f"denied: {decision.reason}"}
                        ),
                    }
                )
                continue
            try:
                res = await rpc.execute_tool(
                    InternalToolRequest(
                        tool_name=tc.name, args=sub_args, run_id=job.run_id
                    )
                )
                payload = {"tool": tc.name, **res.model_dump()}
            except Exception as exc:
                payload = {"tool": tc.name, "ok": False, "error": str(exc)}
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tc.id,
                    "content": json.dumps(payload, default=str, separators=(",", ":")),
                }
            )

    return (
        {
            "ok": True,
            "agent": spec.agent_id,
            "result": summary or "Subagent reached step limit without final answer.",
            "summary": f"Subagent {spec.name} finished",
        },
        used_calls,
        used_tokens,
    )

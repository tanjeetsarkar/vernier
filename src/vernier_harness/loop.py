"""Pillar 1: Checkpointed finite-state-machine agent loop (`INIT -> ... -> COMMIT`)."""

from __future__ import annotations

import inspect
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import ValidationError

from vernier_contracts.jobs import CheckpointState, RunJob, RunLoopState
from vernier_contracts.rpc import (
    InternalActionRequest,
    InternalApprovalCreateRequest,
    InternalToolRequest,
    InternalToolSpec,
    RunCommitRequest,
)
from vernier_harness.config import HarnessSettings
from vernier_harness.context import HarnessContextManager, prefix_sha256
from vernier_harness.llm import HarnessLLMClient, HarnessLLMError
from vernier_harness.memory import (
    MEMORY_UPDATE_TOOL_SCHEMA,
    BoundedMemoryManager,
    FrozenMemorySnapshot,
    MemoryUpdateInput,
)
from vernier_harness.permission import PermissionGate
from vernier_harness.pg_store import HarnessPgStore
from vernier_harness.tools import CoreRpcClient, CoreRpcError, map_tool_alias, peek_jwt_claims
from vernier_harness.verifier import EVIDENCE_ID_RE, verify_before_commit

log = logging.getLogger(__name__)
_URL_RE = re.compile(r"https?://[^\s<>\"')\]]+")

LoopOutcome = Literal["completed", "paused_hitl", "failed", "cancelled"]
EventPublisher = Callable[[str, str, dict[str, Any]], Awaitable[None]]
CheckpointHook = Callable[[CheckpointState], Awaitable[None] | None]


def _tool_msg(call_id: str, tool_name: str, payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "role": "tool",
        "tool_call_id": call_id,
        "content": json.dumps({"tool": tool_name, **payload}, default=str, separators=(",", ":")),
    }


def _to_openai_schema(spec: InternalToolSpec) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": spec.name,
            "description": spec.description,
            "parameters": spec.parameters,
        },
    }


class HarnessLoop:
    """Runs one `RunJob` segment with step checkpointing, strict budgets, and crash recovery."""

    def __init__(
        self,
        *,
        settings: HarnessSettings,
        pg: HarnessPgStore,
        llm: HarnessLLMClient,
        rpc: CoreRpcClient,
        publish_event: EventPublisher,
        on_after_checkpoint: CheckpointHook | None = None,
    ) -> None:
        self.settings = settings
        self.pg = pg
        self.llm = llm
        self.rpc = rpc
        self.publish_event = publish_event
        self.on_after_checkpoint = on_after_checkpoint
        self.memory = BoundedMemoryManager(
            pg,
            project_char_limit=settings.project_memory_char_limit,
            user_char_limit=settings.user_memory_char_limit,
        )
        self.context = HarnessContextManager(
            planner_rules=settings.load_planner_prompt(),
            tier1_max_tokens=settings.tier1_max_tokens,
            tier2_max_tokens=settings.tier2_max_tokens,
            max_context_tokens=settings.max_context_tokens,
        )

    async def _save_cp(
        self,
        *,
        run_id: str,
        step_index: int,
        state: RunLoopState,
        bundle_pins: dict[str, str],
        frozen_memory_dict: dict[str, str],
        messages: list[dict[str, Any]],
        observed_ids: set[str],
        observed_urls: set[str],
        steps_used: int,
        tokens_used: int,
        active_ms: int,
    ) -> CheckpointState:
        cp = CheckpointState(
            run_id=run_id,
            step_index=step_index,
            state=state,
            bundle_pins_json=dict(bundle_pins),
            frozen_memory_json=dict(frozen_memory_dict),
            messages_json=[dict(m) for m in messages],
            observed_ids_json=sorted(observed_ids),
            observed_urls_json=sorted(observed_urls),
            steps_used=steps_used,
            tokens_used=tokens_used,
            active_ms=active_ms,
            created_at=datetime.now(UTC),
        )
        await self.pg.save_checkpoint(cp)
        if self.on_after_checkpoint is not None:
            res = self.on_after_checkpoint(cp)
            if inspect.isawaitable(res):
                await res
        return cp

    async def _is_cancelled(self, run_id: str) -> bool:
        return (await self.pg.get_run_status(run_id)) == "cancelled"

    async def _fail(self, run_id: str, started: float, active_ms: int, error: str) -> LoopOutcome:
        total_ms = active_ms + int((time.monotonic() - started) * 1000)
        await self.pg.update_run_state(
            run_id, status="failed", active_ms=total_ms, error=error[:500]
        )
        await self.publish_event(run_id, "run_failed", {"error": error[:500]})
        return "failed"

    async def execute(self, job: RunJob) -> LoopOutcome:
        started = time.monotonic()
        limits = self.settings.load_agents_yaml()
        max_steps = min(job.budget.max_steps, limits.max_steps)
        max_tool_calls = min(job.budget.max_tool_calls, limits.max_tool_calls)
        max_tokens = min(job.budget.max_tokens, limits.max_tokens)
        timeout_ms = min(job.budget.default_timeout_seconds, limits.default_timeout_seconds) * 1000

        if await self._is_cancelled(job.run_id):
            return "cancelled"

        await self.pg.update_run_state(job.run_id, status="running")
        claims = peek_jwt_claims(self.rpc.token)
        capabilities = [str(c) for c in claims.get("capabilities", [])]

        tool_specs = await self.rpc.list_tools()
        action_specs = {s.name: s for s in tool_specs if s.category == "action"}
        offered_schemas = [_to_openai_schema(s) for s in tool_specs] + [MEMORY_UPDATE_TOOL_SCHEMA]
        gate = PermissionGate(
            capabilities=capabilities,
            action_names=set(action_specs),
            require_hitl_for_actions=limits.require_hitl_for_actions,
        )

        # INIT / Crash-Resume from latest `run_checkpoints` row.
        latest = await self.pg.load_latest_checkpoint(job.run_id)
        if latest is None:
            await self.publish_event(
                job.run_id,
                "run_started",
                {"thread_id": job.thread_id, "model": self.llm.model, "mode": "remote"},
            )
            frozen_mem = await self.memory.snapshot(job.project_id, job.user_id)
            skills = await self.pg.list_active_skills(job.project_id)
            bundle_pins = {
                **{s.plugin_id: s.bundle_sha256 for s in skills},
                **job.bundle_pins,
            }
            intel = await self.rpc.get_project_intel(job.project_id)
            summary, recent_turns = await self.pg.get_thread_memory_and_recent_turns(
                job.thread_id, job.run_id, limit=3
            )
            messages = self.context.build_opening_messages(
                frozen_memory=frozen_mem,
                skills=skills,
                project_state_text=intel.tier1_text,
                thread_summary=summary,
                recent_turns=recent_turns,
                user_prompt=job.prompt,
            )
            frozen_mem_dict = {
                **frozen_mem.to_dict(),
                "_prefix_sha256": prefix_sha256(messages[0]["content"]),
            }
            observed_ids: set[str] = {str(d["id"]) for d in intel.datasets if d.get("id")}
            observed_urls: set[str] = set(_URL_RE.findall(job.prompt))
            step_index = 0
            steps_used = 0
            tokens_used = 0
            active_ms = 0
            await self._save_cp(
                run_id=job.run_id,
                step_index=step_index,
                state="INIT",
                bundle_pins=bundle_pins,
                frozen_memory_dict=frozen_mem_dict,
                messages=messages,
                observed_ids=observed_ids,
                observed_urls=observed_urls,
                steps_used=steps_used,
                tokens_used=tokens_used,
                active_ms=active_ms,
            )
        else:
            bundle_pins = dict(latest.bundle_pins_json)
            frozen_mem_dict = dict(latest.frozen_memory_json)
            messages = [dict(m) for m in latest.messages_json]
            observed_ids = set(latest.observed_ids_json)
            observed_urls = set(latest.observed_urls_json)
            step_index = latest.step_index
            steps_used = latest.steps_used
            tokens_used = latest.tokens_used
            active_ms = latest.active_ms
            if not messages:
                frozen_mem = FrozenMemorySnapshot.from_dict(frozen_mem_dict)
                messages = self.context.build_opening_messages(
                    frozen_memory=frozen_mem,
                    skills=[],
                    project_state_text="",
                    thread_summary="",
                    recent_turns=[],
                    user_prompt=job.prompt,
                )

        # Resume after HITL approval decision.
        if job.resume_approval_id:
            call_id = f"resume_{job.resume_approval_id}"
            if not any(m.get("tool_call_id") == call_id for m in messages):
                approval = await self.rpc.get_approval(job.resume_approval_id)
                if approval.status != "approved":
                    note = f": {approval.note}" if approval.note else ""
                    messages.append(
                        _tool_msg(
                            call_id,
                            approval.action_plugin,
                            {"ok": False, "error": f"rejected by user{note}; do not retry"},
                        )
                    )
                else:
                    stored_args = _find_call_args(messages, approval.action_plugin)
                    try:
                        act_res = await self.rpc.execute_action(
                            InternalActionRequest(
                                approval_id=approval.approval_id,
                                action_name=approval.action_plugin,
                                args=stored_args,
                                args_digest=approval.args_digest,
                                run_id=job.run_id,
                            )
                        )
                        messages.append(
                            _tool_msg(call_id, approval.action_plugin, act_res.model_dump())
                        )
                    except CoreRpcError as exc:
                        if exc.status_code == 409:
                            messages.append(
                                _tool_msg(
                                    call_id,
                                    approval.action_plugin,
                                    {"ok": True, "summary": "Action was already executed"},
                                )
                            )
                        else:
                            messages.append(
                                _tool_msg(
                                    call_id,
                                    approval.action_plugin,
                                    {"ok": False, "error": exc.detail},
                                )
                            )
                step_index += 1
                await self._save_cp(
                    run_id=job.run_id,
                    step_index=step_index,
                    state="ACT",
                    bundle_pins=bundle_pins,
                    frozen_memory_dict=frozen_mem_dict,
                    messages=messages,
                    observed_ids=observed_ids,
                    observed_urls=observed_urls,
                    steps_used=steps_used,
                    tokens_used=tokens_used,
                    active_ms=active_ms + int((time.monotonic() - started) * 1000),
                )

        tool_calls_used = sum(1 for m in messages if m.get("role") == "tool")

        while True:
            if await self._is_cancelled(job.run_id):
                return "cancelled"

            elapsed_ms = active_ms + int((time.monotonic() - started) * 1000)
            if steps_used >= max_steps:
                return await self._fail(
                    job.run_id, started, active_ms, f"budget_exceeded: max_steps ({max_steps})"
                )
            if tokens_used >= max_tokens:
                return await self._fail(
                    job.run_id, started, active_ms, f"budget_exceeded: max_tokens ({max_tokens})"
                )
            if elapsed_ms >= timeout_ms:
                return await self._fail(
                    job.run_id,
                    started,
                    active_ms,
                    f"timeout: exceeded active time limit ({timeout_ms // 1000}s)",
                )

            # Ensure token stays valid across long loops.
            await self.rpc.ensure_fresh_token()

            # THINK
            pruned = self.context.prune_messages(messages)
            llm_started = time.monotonic()
            try:
                response = await self.llm.chat(pruned, offered_schemas, tier="primary")
            except HarnessLLMError as exc:
                return await self._fail(job.run_id, started, active_ms, f"llm_error: {exc}")
            llm_ms = int((time.monotonic() - llm_started) * 1000)
            steps_used += 1
            tokens_used += response.total_tokens

            await self.pg.record_llm_usage(
                project_id=job.project_id,
                user_id=job.user_id,
                run_id=job.run_id,
                model=self.llm.model,
                tier="primary",
                prompt_tokens=response.prompt_tokens,
                completion_tokens=response.completion_tokens,
                latency_ms=llm_ms,
            )
            await self.pg.update_run_state(
                job.run_id, steps_used=steps_used, tokens_used=tokens_used
            )

            assistant_msg: dict[str, Any] = {"role": "assistant", "content": response.content}
            if response.tool_calls:
                assistant_msg["tool_calls"] = [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {"name": tc.name, "arguments": tc.arguments},
                    }
                    for tc in response.tool_calls
                ]
            messages.append(assistant_msg)
            step_index += 1
            await self._save_cp(
                run_id=job.run_id,
                step_index=step_index,
                state="THINK",
                bundle_pins=bundle_pins,
                frozen_memory_dict=frozen_mem_dict,
                messages=messages,
                observed_ids=observed_ids,
                observed_urls=observed_urls,
                steps_used=steps_used,
                tokens_used=tokens_used,
                active_ms=active_ms + int((time.monotonic() - started) * 1000),
            )

            if not response.tool_calls:
                if not response.content:
                    return await self._fail(
                        job.run_id, started, active_ms, "llm_error: model returned an empty response"
                    )
                if await self._is_cancelled(job.run_id):
                    return "cancelled"
                # VERIFY -> COMMIT
                verified = await verify_before_commit(
                    prompt=job.prompt,
                    answer=response.content,
                    messages=messages,
                    observed_ids=observed_ids,
                    llm=self.llm,
                )
                try:
                    await self.rpc.commit_run(
                        job.run_id,
                        RunCommitRequest(
                            final_answer=verified.answer,
                            observed_ids=sorted(observed_ids),
                            unverified_ids=verified.unverified_ids,
                            provenance={"uncertainty_flags": verified.uncertainty_flags},
                            sql_results=verified.sql_results,
                            doc_snippets=verified.doc_snippets,
                            update_living_report=True,
                        ),
                    )
                except CoreRpcError as exc:
                    if exc.status_code == 409 and await self._is_cancelled(job.run_id):
                        return "cancelled"
                    return await self._fail(job.run_id, started, active_ms, str(exc))

                step_index += 1
                total_ms = active_ms + int((time.monotonic() - started) * 1000)
                await self.pg.update_run_state(job.run_id, active_ms=total_ms)
                await self._save_cp(
                    run_id=job.run_id,
                    step_index=step_index,
                    state="COMMIT",
                    bundle_pins=bundle_pins,
                    frozen_memory_dict=frozen_mem_dict,
                    messages=messages,
                    observed_ids=observed_ids,
                    observed_urls=observed_urls,
                    steps_used=steps_used,
                    tokens_used=tokens_used,
                    active_ms=total_ms,
                )
                return "completed"

            # GATE -> ACT
            if response.content:
                await self.publish_event(
                    job.run_id, "thinking", {"text": response.content[:400]}
                )

            paused_payload: dict[str, Any] | None = None
            for tc in response.tool_calls:
                if await self._is_cancelled(job.run_id):
                    return "cancelled"
                if paused_payload is not None:
                    messages.append(
                        _tool_msg(
                            tc.id,
                            tc.name,
                            {"ok": False, "error": "deferred: awaiting user approval"},
                        )
                    )
                    continue
                if tool_calls_used >= max_tool_calls:
                    return await self._fail(
                        job.run_id,
                        started,
                        active_ms,
                        f"budget_exceeded: max_tool_calls ({max_tool_calls})",
                    )
                tool_calls_used += 1
                await self.pg.update_run_state(job.run_id, tool_calls_used=tool_calls_used)

                resolved_name, is_sandbox = map_tool_alias(tc.name)
                if is_sandbox:
                    messages.append(
                        _tool_msg(
                            tc.id,
                            tc.name,
                            {
                                "ok": False,
                                "error": "sandbox execution is not available until Phase 4 (vernier-sandbox)",
                            },
                        )
                    )
                    continue
                try:
                    raw_args = json.loads(tc.arguments or "{}")
                    if not isinstance(raw_args, dict):
                        raise ValueError("tool arguments must be a JSON object")
                except (json.JSONDecodeError, ValueError) as exc:
                    messages.append(
                        _tool_msg(tc.id, resolved_name, {"ok": False, "error": str(exc)})
                    )
                    continue

                decision = gate.evaluate(resolved_name, raw_args)
                if decision.decision == "DENY":
                    messages.append(
                        _tool_msg(
                            tc.id, resolved_name, {"ok": False, "error": f"denied: {decision.reason}"}
                        )
                    )
                    continue

                if decision.decision == "ASK":
                    action_spec = action_specs.get(resolved_name)
                    approval = await self.rpc.create_approval(
                        InternalApprovalCreateRequest(
                            run_id=job.run_id,
                            action_plugin=resolved_name,
                            action_args=raw_args,
                            reason=action_spec.description if action_spec else decision.reason,
                            tool_call_id=tc.id,
                        )
                    )
                    paused_payload = {
                        "approval_id": approval.approval_id,
                        "action": resolved_name,
                        "reason": action_spec.description if action_spec else decision.reason,
                        "label": resolved_name,
                        "args_digest": approval.args_digest,
                    }
                    continue

                # Local Harness-owned tool: `memory_update`
                if resolved_name == "memory_update":
                    try:
                        mem_params = MemoryUpdateInput.model_validate(raw_args)
                    except ValidationError as exc:
                        messages.append(
                            _tool_msg(tc.id, resolved_name, {"ok": False, "error": str(exc)})
                        )
                    else:
                        mem_res = await self.memory.apply_update(
                            project_id=job.project_id,
                            user_id=job.user_id,
                            actor_id=job.user_id,
                            params=mem_params,
                        )
                        messages.append(_tool_msg(tc.id, resolved_name, mem_res))
                    continue

                # Core RPC tool call
                try:
                    tool_res = await self.rpc.execute_tool(
                        InternalToolRequest(
                            tool_name=resolved_name,
                            args=raw_args,
                            run_id=job.run_id,
                            observed_ids=sorted(observed_ids),
                            observed_urls=sorted(observed_urls),
                        )
                    )
                except CoreRpcError as exc:
                    messages.append(
                        _tool_msg(tc.id, resolved_name, {"ok": False, "error": exc.detail})
                    )
                    continue

                msg = _tool_msg(tc.id, resolved_name, tool_res.model_dump())
                messages.append(msg)
                observed_ids |= set(EVIDENCE_ID_RE.findall(msg["content"]))
                observed_ids |= set(tool_res.citations)
                observed_urls |= {
                    u for u in tool_res.leads if u.startswith(("http://", "https://"))
                }
                await self.publish_event(
                    job.run_id,
                    "tool_result",
                    {
                        "step_id": f"stp_{step_index}",
                        "tool": resolved_name,
                        "ok": tool_res.ok,
                        "summary": tool_res.summary,
                        "details": tool_res.details,
                        "citations": tool_res.citations,
                    },
                )

            step_index += 1
            if paused_payload is not None:
                total_ms = active_ms + int((time.monotonic() - started) * 1000)
                await self.pg.update_run_state(
                    job.run_id, status="awaiting_approval", active_ms=total_ms
                )
                await self._save_cp(
                    run_id=job.run_id,
                    step_index=step_index,
                    state="PAUSED_HITL",
                    bundle_pins=bundle_pins,
                    frozen_memory_dict=frozen_mem_dict,
                    messages=messages,
                    observed_ids=observed_ids,
                    observed_urls=observed_urls,
                    steps_used=steps_used,
                    tokens_used=tokens_used,
                    active_ms=total_ms,
                )
                await self.publish_event(job.run_id, "approval_required", paused_payload)
                return "paused_hitl"

            await self._save_cp(
                run_id=job.run_id,
                step_index=step_index,
                state="ACT",
                bundle_pins=bundle_pins,
                frozen_memory_dict=frozen_mem_dict,
                messages=messages,
                observed_ids=observed_ids,
                observed_urls=observed_urls,
                steps_used=steps_used,
                tokens_used=tokens_used,
                active_ms=active_ms + int((time.monotonic() - started) * 1000),
            )


def _find_call_args(messages: list[dict[str, Any]], action_name: str) -> dict[str, Any]:
    """Retrieve the original arguments proposed for `action_name` from the checkpointed transcript."""
    for msg in reversed(messages):
        if msg.get("role") != "assistant":
            continue
        for tc in msg.get("tool_calls") or []:
            fn = tc.get("function") or {}
            if fn.get("name") == action_name:
                try:
                    parsed = json.loads(fn.get("arguments") or "{}")
                    if isinstance(parsed, dict):
                        return parsed
                except json.JSONDecodeError:
                    return {}
    return {}

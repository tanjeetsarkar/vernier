"""Bounded, observable agent loop with a human-in-the-loop gate for side-effecting actions.

One `run()` call drives a run segment: route → (think → act)* → answer, or until an action
needs approval, a budget is exhausted, the user cancels, or the model fails. Every unit of
work is wrapped in a visible step (see `events.StepRecorder`), and the full transcript is
persisted after each turn so a paused run resumes exactly where it stopped.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from typing import Any

from omni_bi.harness.dispatch import EVIDENCE_ID_RE, CallError, ToolDispatcher, rebuild_observed
from omni_bi.harness.events import EventBus, StepRecorder
from omni_bi.harness.llm import LLMError, ToolCall
from omni_bi.harness.prompts import (
    FINAL_STEP_NOTE,
    assistant_message,
    error_message,
    opening_messages,
)
from omni_bi.harness.reflector import Reflector
from omni_bi.harness.routing import SourceRouter
from omni_bi.models import ActivityDetail, ApprovalRequest, Citation, Run, new_id, utcnow
from omni_bi.plugins.protocols import PluginContext
from omni_bi.redact import redact_text
from omni_bi.services import Services, WebPolicy

log = logging.getLogger(__name__)


class BudgetExceededError(RuntimeError):
    pass


def args_digest(args: dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(args, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


class RunEngine:
    def __init__(self, services: Services, bus: EventBus, reflector: Reflector) -> None:
        self.services = services
        self.store = services.store
        self.bus = bus
        self.reflector = reflector
        self.router = SourceRouter(services.registry, bus)

    async def run(self, run_id: str, *, resume_approval_id: str | None = None) -> None:
        run = await self.store.get_run(run_id)
        if run is None:
            raise KeyError(run_id)
        started = time.monotonic()
        try:
            remaining = run.budget.timeout_seconds - run.active_ms / 1000
            if remaining <= 0:
                raise BudgetExceededError("time budget exhausted")
            async with asyncio.timeout(remaining):
                await self._segment(run, resume_approval_id)
        except asyncio.CancelledError:
            await asyncio.shield(
                self._end(run_id, started, "cancelled", "run_cancelled", reason="Cancelled by user")
            )
            raise
        except TimeoutError:
            await self._end(
                run_id,
                started,
                "failed",
                "run_failed",
                error="budget_exceeded: time budget exhausted",
            )
        except BudgetExceededError as exc:
            await self._end(
                run_id, started, "failed", "run_failed", error=f"budget_exceeded: {exc}"
            )
        except LLMError as exc:
            await self._end(
                run_id,
                started,
                "failed",
                "run_failed",
                error=f"llm_error: {redact_text(str(exc), 300)}",
            )
        except Exception as exc:
            log.exception("run %s crashed", run_id)
            await self._end(
                run_id,
                started,
                "failed",
                "run_failed",
                error=f"internal_error: {type(exc).__name__}",
            )
        else:
            await self._add_active(run_id, started)

    async def _segment(self, run: Run, resume_approval_id: str | None) -> None:
        policy = await self.services.web_policy()
        project = await self.services.require_project(run.project_id)
        ctx = self.services.context(
            run.id,
            web=policy,
            project_id=project.id,
            include_global_knowledge=project.include_global_knowledge,
        )
        dispatcher = ToolDispatcher(
            self.services.registry,
            self.store,
            self.bus,
            ctx,
            self.services.settings.tool_timeout_seconds,
            provenance=run.provenance,
        )
        await self.store.update_run(run.id, status="running")
        if resume_approval_id is None:
            await self.bus.publish(
                run.id,
                "run_started",
                {
                    "thread_id": run.thread_id,
                    "budget": run.budget.model_dump(),
                    "model": self.services.llm.model,
                    "web_search": "enabled"
                    if policy.search_effective
                    else (policy.reason or "off"),
                },
            )
            plan = await self.router.plan(run.id, run.prompt, ctx, policy.reason)
            messages = await opening_messages(
                self.store, run, plan.plan_text, include_global=ctx.include_global_knowledge
            )
            await self.store.set_run_messages(run.id, messages)
        else:
            messages = await self.store.get_run_messages(run.id)
            datasets = await self.store.list_datasets(project_id=run.project_id)
            ctx.private_terms |= {d.name for d in datasets} | {
                c.name for d in datasets for c in d.columns
            }
            rebuild_observed(ctx, messages)
            messages.append(await self._resolve_action(resume_approval_id, dispatcher))
            await self.store.set_run_messages(run.id, messages)
        offered = self._offered(policy)
        recorder = StepRecorder(self.bus, run.id)
        while True:
            current = await self.store.get_run(run.id)
            assert current is not None
            budget = current.budget
            if current.tokens_used >= budget.max_total_tokens:
                raise BudgetExceededError("token budget exhausted")
            if current.steps_used >= budget.max_steps:
                raise BudgetExceededError("step budget exhausted")
            final = current.steps_used >= budget.max_steps - 1
            tools = [] if final else self.services.registry.tool_schemas(offered)
            convo = (
                [*messages, {"role": "system", "content": FINAL_STEP_NOTE}] if final else messages
            )
            label = "Writing the final answer" if final else "Deciding the next step"
            async with recorder.step("synthesis" if final else "llm", label) as step:
                response = await self.services.llm.chat(convo, tools)
                calls = [] if final else response.tool_calls
                step.summary = (
                    f"Next: {', '.join(c.name for c in calls)}"
                    if calls
                    else "Answer drafted"
                    if response.content
                    else "No answer produced"
                )
                step.details = [
                    ActivityDetail(
                        label="Step", value=f"{current.steps_used + 1} of {budget.max_steps}"
                    ),
                    ActivityDetail(label="Tokens", value=str(response.total_tokens)),
                ]
            await self.store.update_run(
                run.id,
                steps_used=current.steps_used + 1,
                tokens_used=current.tokens_used + response.total_tokens,
            )
            if response.content and calls:
                await self.bus.publish(
                    run.id, "thinking", {"text": redact_text(response.content, 400)}
                )
            messages.append(assistant_message(response.content, [c.model_dump() for c in calls]))
            if not calls:
                await self.store.set_run_messages(run.id, messages)
                if not response.content:
                    if final:
                        raise BudgetExceededError("step budget exhausted before an answer")
                    raise LLMError("model returned an empty response")
                await self._complete(run.id, ctx, dispatcher, response.content)
                return
            paused = await self._handle_calls(run.id, calls, messages, dispatcher, offered)
            await self.store.set_run_messages(run.id, messages)
            if paused is not None:
                await self.store.update_run(
                    run.id, status="awaiting_approval", provenance=dispatcher.provenance.raw()
                )
                await self.bus.publish(run.id, "approval_required", paused)
                return

    def _offered(self, policy: WebPolicy) -> set[str]:
        registry = self.services.registry
        names: set[str] = set()
        for name in registry.callable_names():
            plugin = registry.get_callable(name)
            uses_web = bool(getattr(plugin, "uses_web", False))
            if uses_web:
                allowed = (
                    policy.search_effective if name == "web_search" else policy.fetch_effective
                )
                if allowed:
                    names.add(name)
            elif registry.availability(plugin) is None:
                names.add(name)
        return names

    async def _handle_calls(
        self,
        run_id: str,
        calls: list[ToolCall],
        messages: list[dict[str, Any]],
        dispatcher: ToolDispatcher,
        offered: set[str],
    ) -> dict[str, Any] | None:
        pending: dict[str, Any] | None = None
        for call in calls:
            if pending is not None:
                messages.append(
                    error_message(
                        call.id,
                        call.name,
                        "deferred: an earlier action is awaiting user approval; call again later if still needed",
                    )
                )
                continue
            run = await self.store.get_run(run_id)
            assert run is not None
            if run.tool_calls_used >= run.budget.max_tool_calls:
                messages.append(
                    await dispatcher.report_error(call.id, call.name, "tool call budget exhausted")
                )
                continue
            await self.store.update_run(run_id, tool_calls_used=run.tool_calls_used + 1)
            try:
                plugin, params = dispatcher.resolve(call.name, call.arguments, offered)
            except CallError as exc:
                messages.append(await dispatcher.report_error(call.id, call.name, str(exc)))
                continue
            if call.name not in self.services.registry.actions:
                messages.append(await dispatcher.execute(call.id, call.name, plugin, params))
                continue
            args = params.model_dump(mode="json")
            approval = ApprovalRequest(
                id=new_id("apr"),
                run_id=run_id,
                action_plugin=call.name,
                action_args=args,
                args_digest=args_digest(args),
                reason=plugin.description,
                tool_call_id=call.id,
                created_at=utcnow(),
            )
            await self.store.create_approval(approval)
            details = dispatcher.call_details(call.name, plugin, params)
            async with dispatcher.recorder.step(
                "action", f"Requesting approval: {call.name}"
            ) as step:
                step.summary, step.details = "Waiting for your approval", details
            pending = {
                "approval_id": approval.id,
                "action": call.name,
                "reason": approval.reason,
                "label": getattr(plugin, "activity_label", call.name),
                "details": [d.model_dump() for d in details],
            }
        return pending

    async def _resolve_action(self, approval_id: str, dispatcher: ToolDispatcher) -> dict[str, Any]:
        approval = await self.store.get_approval(approval_id)
        assert approval is not None and approval.tool_call_id is not None
        name = approval.action_plugin
        if approval.status != "approved":
            note = f": {approval.note}" if approval.note else ""
            return error_message(
                approval.tool_call_id, name, f"rejected by user{note}; do not retry this action"
            )
        plugin = self.services.registry.actions.get(name)
        if plugin is None or args_digest(approval.action_args) != approval.args_digest:
            await self.store.set_approval_execution(approval_id, "failed")
            return error_message(
                approval.tool_call_id, name, "action unavailable or arguments changed"
            )
        await self.store.set_approval_execution(approval_id, "running")
        params = plugin.InputSchema.model_validate(approval.action_args)
        message = await dispatcher.execute(
            approval.tool_call_id, name, plugin, params, kind="action"
        )
        ok = json.loads(message["content"]).get("ok", False)
        await self.store.set_approval_execution(approval_id, "succeeded" if ok else "failed")
        return message

    async def _complete(
        self, run_id: str, ctx: PluginContext, dispatcher: ToolDispatcher, answer: str
    ) -> None:
        mentioned = list(dict.fromkeys(EVIDENCE_ID_RE.findall(answer)))
        unverified = [i for i in mentioned if i not in ctx.observed_ids]
        for bad in unverified:
            answer = answer.replace(bad, "unverified-source")
        citations = [
            c
            for i in mentioned
            if i not in unverified and (c := await self._citation(i, ctx.project_id))
        ]
        provenance = await dispatcher.provenance.finalize([c.id for c in citations], unverified)
        await self.store.update_run(
            run_id, status="completed", final_answer=answer, provenance=provenance
        )
        await self.services.maybe_auto_name_project(ctx.project_id)
        await self.bus.publish(
            run_id,
            "run_completed",
            {
                "final_answer": answer,
                "citations": [c.model_dump(mode="json") for c in citations],
                "unverified_ids": unverified,
                "provenance": provenance.model_dump(mode="json"),
            },
        )
        self.reflector.submit(self.reflector.on_run_finished(run_id))

    async def _citation(self, evidence_id: str, project_id: str) -> Citation | None:
        prefix = evidence_id.split("_", 1)[0]
        if prefix == "doc" and (
            doc := await self.store.get_document(evidence_id, project_id=project_id)
        ):
            return Citation(id=doc.id, kind="document", title=doc.title, source_uri=doc.source_uri)
        if prefix == "ds" and (
            ds := await self.store.get_dataset(evidence_id, project_id=project_id)
        ):
            return Citation(id=ds.id, kind="dataset", title=ds.name, source_uri=ds.source_uri)
        if prefix == "viz" and (
            view := await self.store.get_view(evidence_id, project_id=project_id)
        ):
            return Citation(id=view.id, kind="view", title=view.title)
        if (
            prefix == "dec"
            and (dec := await self.store.get_decision(evidence_id))
            and dec.project_id == project_id
        ):
            return Citation(id=dec.id, kind="decision", title=dec.title)
        return None

    async def _add_active(self, run_id: str, started: float) -> None:
        run = await self.store.get_run(run_id)
        if run is not None:
            elapsed = int((time.monotonic() - started) * 1000)
            await self.store.update_run(run_id, active_ms=run.active_ms + elapsed)

    async def _end(
        self, run_id: str, started: float, status: str, event: Any, **payload: str
    ) -> None:
        await self._add_active(run_id, started)
        await self.store.update_run(run_id, status=status, error=payload.get("error"))
        await self.bus.publish(run_id, event, payload)

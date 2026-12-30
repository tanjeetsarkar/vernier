"""Observable agent loop with a human-in-the-loop gate for side-effecting actions.

One `run()` call drives a run segment: route → (think → act)* → answer, or until an action
needs approval, the run times out, the user cancels, or the model fails. Every unit of
work is wrapped in a visible step (see `events.StepRecorder`), and the full transcript is
persisted after each turn so a paused run resumes exactly where it stopped.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any

from omni_bi.harness.auto_visualizer import (
    derive_safe_title,
    ensure_mandatory_view,
    extract_tool_outputs,
)
from omni_bi.harness.context_manager import ContextManager
from omni_bi.harness.dispatch import EVIDENCE_ID_RE, CallError, ToolDispatcher, rebuild_observed
from omni_bi.harness.events import RunEventBus, StepRecorder
from omni_bi.harness.llm import LLMError, MockLLMClient, ToolCall
from omni_bi.harness.prompts import (
    assistant_message,
    error_message,
    opening_messages,
)
from omni_bi.harness.reflector import Reflector
from omni_bi.harness.routing import RoutingPlan, SourceRouter
from omni_bi.harness.web_organizer import WebOrganizer
from omni_bi.models import (
    ActivityDetail,
    ApprovalRequest,
    Citation,
    ExecutionProvenance,
    Run,
    ViewSpec,
    new_id,
    utcnow,
)
from omni_bi.ontology import extract_triples_from_text, triples_to_ontology
from omni_bi.plugins.packs import select_pack_for_query
from omni_bi.plugins.protocols import PluginContext
from omni_bi.redact import redact_text
from omni_bi.reports import reconcile_turn_into_report
from omni_bi.security.audit import record_audit_event
from omni_bi.services import Services, WebPolicy
from omni_bi.telemetry_usage import (
    ProjectBudgetExceededError,
    UserBudgetExceededError,
    check_project_budget,
    check_user_budget,
    record_usage,
    usage_scope,
)
from vernier_contracts.principal import canonical_args_digest
from vernier_contracts.reports_v2 import ReportBlueprint

log = logging.getLogger(__name__)


def args_digest(args: dict[str, Any]) -> str:
    return canonical_args_digest(args)


class RunEngine:
    def __init__(self, services: Services, bus: RunEventBus, reflector: Reflector) -> None:
        self.services = services
        self.store = services.store
        self.bus = bus
        self.reflector = reflector
        self.router = SourceRouter(services.registry, bus)
        self.organizer = WebOrganizer()
        self.context_manager = ContextManager(self.store)

    async def run(
        self,
        run_id: str,
        *,
        resume_approval_id: str | None = None,
        user_id: str = "local",
        model_id: str | None = None,
    ) -> None:
        _ = model_id
        run = await self.store.get_run(run_id)
        if run is None:
            raise KeyError(run_id)
        started = time.monotonic()
        limits = self.services.runtime_config.effective_limits()
        timeout_seconds = limits.wall_clock_seconds
        try:
            if resume_approval_id is None:
                budget = await check_project_budget(
                    self.store, self.services.settings, run.project_id, limits=limits
                )
                if budget.exceeded:
                    raise ProjectBudgetExceededError(budget)
                user_budget = await check_user_budget(self.store, limits, user_id)
                if user_budget.exceeded:
                    raise UserBudgetExceededError(user_budget)
            remaining = timeout_seconds - run.active_ms / 1000
            if remaining <= 0:
                raise TimeoutError
            async with asyncio.timeout(remaining):
                with usage_scope(
                    self.store, project_id=run.project_id, user_id=user_id, run_id=run.id
                ):
                    await self._segment(run, resume_approval_id, user_id=user_id)
        except asyncio.CancelledError:
            await asyncio.shield(
                self._end(
                    run_id, started, "cancelled", "run_cancelled", reason="Cancelled by user"
                )
            )
            raise
        except (ProjectBudgetExceededError, UserBudgetExceededError) as exc:
            await self._end(
                run_id, started, "failed", "run_failed", error=f"budget_exceeded: {exc}"
            )
        except TimeoutError:
            await self._end(
                run_id,
                started,
                "failed",
                "run_failed",
                error=f"timeout: exceeded active time limit ({timeout_seconds}s)",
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
            await record_usage(
                self.store,
                event_kind="run",
                project_id=run.project_id,
                user_id=user_id,
                run_id=run.id,
                latency_ms=int((time.monotonic() - started) * 1000),
                metadata={"status": "segment_completed"},
            )

    async def _segment(
        self, run: Run, resume_approval_id: str | None, *, user_id: str = "local"
    ) -> None:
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
                    "model": self.services.llm.model,
                    "web_search": "enabled"
                    if policy.search_effective
                    else (policy.reason or "off"),
                },
            )
            plan = await self.router.plan(run.id, run.prompt, ctx, policy.reason)
            plan_text = await self._auto_organize(run, plan, ctx, dispatcher)
            prompt_ctx = await self.context_manager.build_prompt_context(
                run.project_id,
                run.thread_id,
                run.prompt,
                turn_evidence=plan_text,
            )
            messages = await opening_messages(
                self.store,
                run,
                prompt_ctx.tier3_evidence or plan_text,
                include_global=ctx.include_global_knowledge,
                project_context=(
                    prompt_ctx.tier1_project_state if prompt_ctx.has_project_intelligence else ""
                ),
                thread_summary=prompt_ctx.tier2_thread_memory,
                recent_history=prompt_ctx.recent_turns,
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
            tools = self.services.registry.tool_schemas(offered)
            async with recorder.step("llm", "Deciding the next step") as step:
                llm_started = time.monotonic()
                response = await self.services.llm.chat(messages, tools)
                await record_usage(
                    self.store,
                    event_kind="llm",
                    project_id=run.project_id,
                    user_id=user_id,
                    run_id=run.id,
                    model=self.services.llm.model,
                    tier="primary",
                    prompt_tokens=response.prompt_tokens,
                    completion_tokens=response.completion_tokens,
                    latency_ms=int((time.monotonic() - llm_started) * 1000),
                )
                calls = response.tool_calls
                step.summary = (
                    f"Next: {', '.join(c.name for c in calls)}"
                    if calls
                    else "Answer drafted"
                    if response.content
                    else "No answer produced"
                )
                step.details = [
                    ActivityDetail(label="Step", value=str(current.steps_used + 1)),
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
                    raise LLMError("model returned an empty response")
                await self._complete(run.id, ctx, dispatcher, response.content, messages)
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
        previous_approval_id = dispatcher.ctx.approval_id
        dispatcher.ctx.approval_id = approval_id
        try:
            message = await dispatcher.execute(
                approval.tool_call_id, name, plugin, params, kind="action"
            )
        finally:
            dispatcher.ctx.approval_id = previous_approval_id
        ok = json.loads(message["content"]).get("ok", False)
        await self.store.set_approval_execution(approval_id, "succeeded" if ok else "failed")
        await record_audit_event(
            self.store,
            action="action.executed",
            actor_id="system",
            actor_role="system",
            target_type="action",
            target_id=name,
            project_id=dispatcher.ctx.project_id,
            outcome="ok" if ok else "error",
            details={"approval_id": approval_id},
        )
        return message

    async def _auto_organize(
        self,
        run: Run,
        plan: RoutingPlan,
        ctx: PluginContext,
        dispatcher: ToolDispatcher,
    ) -> str:
        """Stage 2: acquire and organize public web evidence when coverage is MISSING/PARTIAL."""
        if plan.data_coverage == "SUFFICIENT" or not ctx.web_search_effective:
            return plan.plan_text
        async with dispatcher.recorder.step("probe", "Organizing public web sources") as step:
            organized = await self.organizer.organize(
                run_id=run.id, prompt=run.prompt, plan=plan, ctx=ctx
            )
            for doc in organized.documents:
                dispatcher.provenance.record_source(
                    doc.id, doc.title, doc.source_uri, doc.ingested_at, doc.content_md[:500]
                )
            ext = organized.extracted_table
            if ext is not None:
                cols_preview = ", ".join(c["name"] for c in ext.columns[:6])
                dispatcher.provenance.record_source(
                    ext.dataset_id,
                    ext.table_name,
                    f"web_extracted://{run.id}",
                    utcnow(),
                    f"{ext.row_count} row(s); columns: {cols_preview}",
                )
            if not organized.documents and ext is None:
                step.status = "error" if organized.blocked_count else "skipped"
                step.summary = (
                    f"{organized.blocked_count} source(s) blocked"
                    if organized.blocked_count
                    else "No readable public sources acquired"
                )
                return plan.plan_text
            await self.bus.publish(run.id, "data_organized", organized.event_payload())
            summary = f"Organized {len(organized.documents)} web source(s)"
            details = [
                ActivityDetail(label="Coverage", value=organized.coverage),
                ActivityDetail(label="Sources", value=str(len(organized.documents))),
            ]
            if ext is not None:
                summary += f" into {ext.table_name} ({ext.row_count} rows)"
                details.append(ActivityDetail(label="Extracted table", value=ext.table_name))
            if organized.blocked_count:
                details.append(ActivityDetail(label="Blocked", value=str(organized.blocked_count)))
            step.summary = summary
            step.details = details
        try:
            plan_obj = json.loads(plan.plan_text)
        except json.JSONDecodeError:
            return plan.plan_text
        if not isinstance(plan_obj, dict):
            return plan.plan_text
        plan_obj["organized_web_evidence"] = {
            "coverage": organized.coverage,
            "documents": organized.doc_snippets,
            "extracted_table": ext.model_dump() if ext is not None else None,
        }
        return json.dumps(plan_obj, indent=1, default=str)

    async def _complete(
        self,
        run_id: str,
        ctx: PluginContext,
        dispatcher: ToolDispatcher,
        answer: str,
        messages: list[dict[str, Any]],
    ) -> None:
        existing_views = await self.store.list_views(run_id)
        existing_ids = {v.id for v in existing_views}
        sql_results, doc_snippets = extract_tool_outputs(messages)
        current_run = await self.store.get_run(run_id)
        query = current_run.prompt if current_run is not None else ""
        final_views = ensure_mandatory_view(
            existing_views=existing_views,
            sql_results=sql_results,
            doc_snippets=doc_snippets,
            answer_markdown=answer,
            query=query,
            run_id=run_id,
            title_override=derive_safe_title(sql_results, doc_snippets),
        )
        persisted_views = []
        for view in final_views:
            synthesized = view.id not in existing_ids
            if synthesized:
                view = view.model_copy(
                    update={"provenance": await dispatcher.provenance.for_view(view.source_ids)}
                )
                await self.store.add_view(view)
            persisted_views.append(view)
            await self.bus.publish(
                run_id,
                "view_created",
                {
                    "view_id": view.id,
                    "kind": view.kind,
                    "title": view.title,
                    "source_ids": view.source_ids,
                    "synthesized": synthesized,
                },
            )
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
        if not isinstance(self.services.llm, MockLLMClient):
            await self._extract_ontology(run_id, ctx, query, answer, doc_snippets)
        await self._update_living_report(
            run_id=run_id,
            ctx=ctx,
            query=query,
            answer=answer,
            views=persisted_views,
            sql_results=sql_results,
            doc_snippets=doc_snippets,
            citations=citations,
            provenance=provenance,
        )
        await self.store.update_run(
            run_id, status="completed", final_answer=answer, provenance=provenance
        )
        await self.context_manager.maybe_compress_thread_memory(
            ctx.project_id,
            current_run.thread_id if current_run is not None else "",
            llm=None if isinstance(self.services.llm, MockLLMClient) else self.services.llm,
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
                "view_spec_ids": [v.id for v in persisted_views],
                "provenance_summary": {
                    "rows_analyzed": provenance.rows_analyzed,
                    "total_rows": provenance.total_rows,
                    "source_count": len(provenance.passages),
                    "uncertainty_flags": list(provenance.uncertainty_flags),
                },
            },
        )
        self.reflector.submit(self.reflector.on_run_finished(run_id))

    async def _update_living_report(
        self,
        *,
        run_id: str,
        ctx: PluginContext,
        query: str,
        answer: str,
        views: list[ViewSpec],
        sql_results: list[dict[str, Any]],
        doc_snippets: list[dict[str, Any]],
        citations: list[Citation],
        provenance: ExecutionProvenance,
    ) -> None:
        existing = await self.store.get_latest_report(ctx.project_id)
        existing_bp = await self.store.get_report_blueprint(ctx.project_id)
        proj_prefs = await self.store.get_runtime_settings(f"project:{ctx.project_id}", "preferences")
        draft_bp: ReportBlueprint | None = None
        if isinstance(proj_prefs.get("draft_blueprint"), dict):
            try:
                draft_bp = ReportBlueprint.model_validate(proj_prefs["draft_blueprint"])
            except Exception:
                draft_bp = None
        active_pack_id = str(
            proj_prefs.get("active_pack_id") or (existing.pack_id if existing else "general")
        )
        packs = await self.store.list_research_packs()
        active_pack = next((p for p in packs if p.pack_id == active_pack_id), None)
        max_slots = self.services.runtime_config.effective_limits().max_report_slots
        verified_ids = {s for s in ctx.observed_ids}
        onto_nodes = await self.store.list_ontology_nodes(ctx.project_id)
        onto_edges = await self.store.list_ontology_edges(ctx.project_id) if onto_nodes else []
        reconciled_report, reconciled_bp, diff, changed = reconcile_turn_into_report(
            project_id=ctx.project_id,
            existing_report=existing,
            existing_blueprint=existing_bp,
            draft_blueprint=draft_bp,
            active_pack=active_pack,
            max_slots=max_slots,
            run_id=run_id,
            query=query,
            answer=answer,
            views=views,
            sql_results=sql_results,
            doc_snippets=doc_snippets,
            citations=citations,
            provenance=provenance,
            verified_source_ids=verified_ids,
            ontology_nodes=[n.model_dump(mode="json") for n in onto_nodes[:25]],
            ontology_edges=[e.model_dump(mode="json") for e in onto_edges[:30]],
        )
        await self.store.save_report_with_blueprint_and_diff(
            reconciled_report,
            reconciled_bp,
            diff,
            changed_block_ids=changed,
            patch_summary=[
                {"op": "init" if existing is None else "reconcile", "slot_id": d.slot_id, "change_type": d.change_type}
                for d in diff.block_diffs
            ],
            run_id=run_id,
        )
        locked_count = sum(1 for d in diff.block_diffs if d.change_type == "locked_suggestion")
        if changed or locked_count:
            await self.bus.publish(
                run_id,
                "report_patched",
                {
                    "version": reconciled_report.version,
                    "blueprint_version": reconciled_bp.version,
                    "diff_id": diff.id if diff.block_diffs else None,
                    "changed_block_ids": changed,
                    "locked_suggestion_count": locked_count,
                },
            )

    async def _extract_ontology(
        self,
        run_id: str,
        ctx: PluginContext,
        query: str,
        answer: str,
        doc_snippets: list[dict[str, Any]],
    ) -> None:
        pack = select_pack_for_query(query)
        snippet_text = "\n".join(
            str(d.get("snippet") or "")[:400] for d in doc_snippets[:5] if isinstance(d, dict)
        )
        combined = f"{answer}\n\n{snippet_text}".strip()
        triples = await extract_triples_from_text(combined, llm=self.services.llm, pack=pack)
        if not triples:
            return
        source_id = next(iter(sorted(ctx.observed_ids)), run_id)
        nodes, edges = triples_to_ontology(triples, project_id=ctx.project_id, source_id=source_id)
        if not nodes:
            return
        nodes_added, edges_added, total_nodes = await self.store.upsert_ontology_graph(
            ctx.project_id, nodes, edges
        )
        if nodes_added or edges_added:
            await self.bus.publish(
                run_id,
                "ontology_updated",
                {
                    "nodes_added": nodes_added,
                    "edges_added": edges_added,
                    "total_nodes": total_nodes,
                },
            )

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

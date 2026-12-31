"""Internal Core Data & Egress RPC gateway (`/internal/v1/*`) for `vernier-harness`.

Every endpoint enforces fail-closed HS256 `X-Vernier-Principal` JWT verification (plus optional
`X-Vernier-Service-Auth`). Project scope, actor identity, capabilities, and web egress policy are
derived exclusively from verified JWT claims and server configuration—never from request bodies.
"""

from __future__ import annotations

import asyncio
import hmac
import logging
import re
import time
from typing import Annotated, Any, Literal, cast, get_args

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import ValidationError

from omni_bi.api.deps import ServicesDep
from omni_bi.harness.auto_visualizer import derive_safe_title, ensure_mandatory_view
from omni_bi.harness.context_manager import ContextManager
from omni_bi.harness.events import EventBus, RunEventBus
from omni_bi.harness.llm import chat_with_options
from omni_bi.harness.provenance import harvest_provenance_from_tool_outputs
from omni_bi.llm_gateway import (
    LlmGatewayError,
    LlmGatewayTimeoutError,
    ModelNotAllowedError,
    ProviderNotConfiguredError,
    execute_gateway_chat,
    resolve_model_target,
)
from omni_bi.models import (
    TERMINAL_STATUSES,
    ApprovalRequest,
    Citation,
    ExecutionProvenance,
    ViewSpec,
    new_id,
    utcnow,
)
from omni_bi.ontology import extract_triples_from_text, triples_to_ontology
from omni_bi.ontology.resolver import rank_subgraph
from omni_bi.ontology.schema import ExtractedTriple
from omni_bi.plugins.packs import select_pack_for_query
from omni_bi.plugins.protocols import ToolResult
from omni_bi.plugins.tools.record_decision import record_decision_source_yield
from omni_bi.redact import redact_text
from omni_bi.reports import (
    build_default_blueprint,
    infer_blueprint_from_existing_report,
    reconcile_turn_into_report,
)
from omni_bi.security.audit import AuditAction, record_audit_event
from omni_bi.security.auth import AuthPrincipal, Role
from omni_bi.security.principal_jwt import (
    InternalPrincipalDep,
    PrincipalTokenError,
    require_capability,
    require_principal_context,
    require_service_token_strict,
    sign_principal_token,
    verify_principal_token_for_reissue,
)
from omni_bi.security.rbac import ROLE_RANK, capabilities_for_role
from omni_bi.store.base import MetadataStore
from omni_bi.telemetry_usage import usage_scope
from vernier_contracts.principal import canonical_args_digest
from vernier_contracts.reports_v2 import (
    ReportBlueprint,
    ReportReconciliationBundle,
    RichVizSpec,
)
from vernier_contracts.rpc import (
    InternalActionRequest,
    InternalApprovalCreateRequest,
    InternalApprovalResponse,
    InternalAuditRequest,
    InternalLlmChatRequest,
    InternalLlmChatResponse,
    InternalLlmToolCall,
    InternalToolRequest,
    InternalToolResponse,
    InternalToolSpec,
    InternalToolsResponse,
    ProjectIntelSnapshot,
    RunCommitRequest,
    RunCommitResponse,
    TokenRefreshResponse,
    TokenReissueRequest,
)

log = logging.getLogger(__name__)

router = APIRouter(
    tags=["internal-rpc"],
    dependencies=[Depends(require_principal_context)],
)
reissue_router = APIRouter(tags=["internal-rpc"])

_EVIDENCE_ID_RE = re.compile(r"\b(?:doc|ds|viz|dec)_[0-9a-f]{32}\b")
_VALID_AUDIT_ACTIONS: frozenset[str] = frozenset(get_args(AuditAction))


def _bus(services: ServicesDep) -> RunEventBus:
    return services.bus or EventBus(services.store)


def _to_tool_response(result: ToolResult) -> InternalToolResponse:
    return InternalToolResponse(
        ok=result.ok,
        data=result.data,
        citations=list(result.citations),
        leads=list(result.leads),
        summary=redact_text(result.summary, 400),
        details=[
            {"label": d.label[:80], "value": redact_text(d.value, 600)} for d in result.details
        ],
        view_spec=result.view_spec.model_dump(mode="json") if result.view_spec is not None else None,
        decision=result.decision.model_dump(mode="json") if result.decision is not None else None,
        skipped=result.skipped,
        error=redact_text(result.error, 400) if result.error is not None else None,
        sql_failure=str(result.sql_failure) if result.sql_failure is not None else None,
    )


def _to_approval_response(approval: ApprovalRequest) -> InternalApprovalResponse:
    return InternalApprovalResponse(
        approval_id=approval.id,
        run_id=approval.run_id,
        action_plugin=approval.action_plugin,
        args_digest=approval.args_digest,
        tool_call_id=approval.tool_call_id,
        status=approval.status,
        execution_status=approval.execution_status,
        note=approval.note,
        decided_at=approval.decided_at,
        created_at=approval.created_at,
    )


async def _verified_project_ids(
    store: MetadataStore, project_id: str, candidate_ids: list[str]
) -> set[str]:
    """Keep only evidence IDs that actually exist and belong to `project_id`."""
    verified: set[str] = set()
    for raw_id in dict.fromkeys(candidate_ids):
        if raw_id.startswith("doc_"):
            if await store.get_document(raw_id, project_id=project_id) is not None:
                verified.add(raw_id)
        elif raw_id.startswith("ds_"):
            if await store.get_dataset(raw_id, project_id=project_id) is not None:
                verified.add(raw_id)
        elif raw_id.startswith("viz_"):
            if await store.get_view(raw_id, project_id=project_id) is not None:
                verified.add(raw_id)
        elif raw_id.startswith("dec_"):
            dec = await store.get_decision(raw_id)
            if dec is not None and dec.project_id == project_id:
                verified.add(raw_id)
    return verified


async def _resolve_citation(store: MetadataStore, evidence_id: str, project_id: str) -> Citation | None:
    prefix = evidence_id.split("_", 1)[0]
    if prefix == "doc" and (doc := await store.get_document(evidence_id, project_id=project_id)):
        return Citation(id=doc.id, kind="document", title=doc.title, source_uri=doc.source_uri)
    if prefix == "ds" and (ds := await store.get_dataset(evidence_id, project_id=project_id)):
        return Citation(id=ds.id, kind="dataset", title=ds.name, source_uri=ds.source_uri)
    if prefix == "viz" and (view := await store.get_view(evidence_id, project_id=project_id)):
        return Citation(id=view.id, kind="view", title=view.title)
    if (
        prefix == "dec"
        and (dec := await store.get_decision(evidence_id))
        and dec.project_id == project_id
    ):
        return Citation(id=dec.id, kind="decision", title=dec.title)
    return None


@router.get("/tools", response_model=InternalToolsResponse)
async def list_internal_tools(
    services: ServicesDep,
    principal: InternalPrincipalDep,
) -> InternalToolsResponse:
    """Expose offered Core tool/action JSON schemas so slim Harness never imports `omni_bi`."""
    require_capability(principal, "research:run")
    policy = await services.web_policy()
    registry = services.registry
    specs: list[InternalToolSpec] = []
    for name in sorted(registry.callable_names()):
        plugin = registry.get_callable(name)
        if plugin is None:
            continue
        uses_web = bool(getattr(plugin, "uses_web", False))
        if uses_web:
            allowed = policy.search_effective if name == "web_search" else policy.fetch_effective
            if not allowed:
                continue
        elif registry.availability(plugin) is not None:
            continue
        category: Literal["tool", "action"] = "action" if name in registry.actions else "tool"
        specs.append(
            InternalToolSpec(
                name=name,
                category=category,
                description=plugin.description,
                parameters=registry.input_schema(plugin),
                requires_approval=bool(getattr(plugin, "requires_approval", False)),
                uses_web=uses_web,
                available=True,
            )
        )
    return InternalToolsResponse(tools=specs)


@router.post("/tools/execute", response_model=InternalToolResponse)
async def execute_tool(
    body: InternalToolRequest,
    services: ServicesDep,
    principal: InternalPrincipalDep,
) -> InternalToolResponse:
    """Execute one Core-owned non-action tool strictly scoped to the JWT's `project_id`."""
    require_capability(principal, "research:run")

    if body.tool_name in services.registry.actions:
        raise HTTPException(
            status_code=403,
            detail="action plugins require /internal/v1/actions/execute with an approved approval_id",
        )
    plugin = services.registry.tools.get(body.tool_name)
    if plugin is None:
        raise HTTPException(status_code=404, detail=f"unknown tool: {body.tool_name}")

    if principal.run_id and body.run_id and principal.run_id != body.run_id:
        raise HTTPException(status_code=403, detail="run_id does not match principal token")
    effective_run_id = principal.run_id or body.run_id
    if effective_run_id is not None:
        run = await services.store.get_run(effective_run_id)
        if run is None or run.project_id != principal.project_id:
            raise HTTPException(status_code=404, detail="run not found in principal project")

    try:
        params = plugin.InputSchema.model_validate(body.args)
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=redact_text(str(exc), 400)) from exc

    project = await services.require_project(principal.project_id)
    policy = await services.web_policy()
    ctx = services.context(
        run_id=effective_run_id,
        web=policy,
        project_id=project.id,
        include_global_knowledge=project.include_global_knowledge,
    )
    ctx.observed_ids = await _verified_project_ids(
        services.store, project.id, body.observed_ids
    )
    ctx.observed_urls = {
        url for url in body.observed_urls if isinstance(url, str) and url.startswith(("http://", "https://"))
    }
    datasets = await services.store.list_datasets(project_id=project.id)
    ctx.private_terms = (
        {d.name for d in datasets}
        | {c.name for d in datasets for c in d.columns}
        | {t for t in body.private_terms if isinstance(t, str)}
    )

    try:
        result = await asyncio.wait_for(
            plugin.execute(ctx, params),
            timeout=services.settings.tool_timeout_seconds,
        )
    except TimeoutError:
        result = ToolResult(
            ok=False,
            error=f"timed out after {services.settings.tool_timeout_seconds:g}s",
            summary="Timed out",
        )
    except Exception as exc:
        result = ToolResult(
            ok=False,
            error=redact_text(f"{type(exc).__name__}: {exc}", 300),
            summary="Tool failed",
        )

    if effective_run_id is not None:
        if result.view_spec is not None:
            view = result.view_spec.model_copy(update={"run_id": effective_run_id})
            await services.store.add_view(view)
            result = result.model_copy(update={"view_spec": view})
        if result.decision is not None:
            dec = result.decision.model_copy(
                update={"run_id": effective_run_id, "project_id": project.id}
            )
            await services.store.add_decision(dec)
            await record_decision_source_yield(ctx, dec)
            result = result.model_copy(update={"decision": dec})

    return _to_tool_response(result)


@router.post("/actions/execute", response_model=InternalToolResponse)
async def execute_action(
    body: InternalActionRequest,
    services: ServicesDep,
    principal: InternalPrincipalDep,
) -> InternalToolResponse:
    """Execute an HITL-approved Action plugin with constant-time digest and CAS replay guards."""
    require_capability(principal, "research:run")

    approval = await services.store.get_approval(body.approval_id)
    if approval is None:
        raise HTTPException(status_code=404, detail="approval not found")
    run = await services.store.get_run(approval.run_id)
    if run is None or run.project_id != principal.project_id:
        raise HTTPException(status_code=404, detail="approval not found")
    if principal.run_id and approval.run_id != principal.run_id:
        raise HTTPException(status_code=404, detail="approval not found")
    if body.run_id != approval.run_id:
        raise HTTPException(status_code=403, detail="run_id does not match approval")
    if approval.status != "approved":
        raise HTTPException(status_code=403, detail=f"approval is {approval.status}, not approved")
    if approval.action_plugin != body.action_name:
        raise HTTPException(status_code=403, detail="action_name does not match approval")

    stored_digest = canonical_args_digest(approval.action_args)
    request_digest = canonical_args_digest(body.args)
    if not (
        hmac.compare_digest(stored_digest, approval.args_digest)
        and hmac.compare_digest(body.args_digest, approval.args_digest)
        and hmac.compare_digest(request_digest, approval.args_digest)
    ):
        raise HTTPException(status_code=403, detail="args_digest mismatch")

    plugin = services.registry.actions.get(body.action_name)
    if plugin is None:
        raise HTTPException(status_code=404, detail=f"unknown action: {body.action_name}")

    claimed = await services.store.claim_approval_execution(body.approval_id)
    if not claimed:
        raise HTTPException(status_code=409, detail="approval already executed or running")

    project = await services.require_project(principal.project_id)
    policy = await services.web_policy()
    ctx = services.context(
        run_id=approval.run_id,
        web=policy,
        project_id=project.id,
        include_global_knowledge=project.include_global_knowledge,
    )
    ctx.approval_id = approval.id

    try:
        params = plugin.InputSchema.model_validate(approval.action_args)
        result = await asyncio.wait_for(
            plugin.execute(ctx, params),
            timeout=services.settings.tool_timeout_seconds,
        )
    except TimeoutError:
        result = ToolResult(
            ok=False,
            error=f"timed out after {services.settings.tool_timeout_seconds:g}s",
            summary="Timed out",
        )
    except Exception as exc:
        result = ToolResult(
            ok=False,
            error=redact_text(f"{type(exc).__name__}: {exc}", 300),
            summary="Action failed",
        )

    await services.store.set_approval_execution(
        approval.id, "succeeded" if result.ok else "failed"
    )
    await record_audit_event(
        services.store,
        action="action.executed",
        actor_id=principal.sub,
        actor_role=principal.role,
        target_type="action",
        target_id=body.action_name,
        project_id=principal.project_id,
        outcome="ok" if result.ok else "error",
        details={"approval_id": approval.id, "run_id": approval.run_id},
    )
    return _to_tool_response(result)


@router.post("/runs/{run_id}/commit", response_model=RunCommitResponse)
async def commit_run(
    run_id: str,
    body: RunCommitRequest,
    services: ServicesDep,
    principal: InternalPrincipalDep,
) -> RunCommitResponse:
    """Validate outputs against `principal.project_id`, persist artifacts, and complete the run."""
    require_capability(principal, "research:run")
    if principal.run_id and principal.run_id != run_id:
        raise HTTPException(status_code=403, detail="run_id does not match principal token")
    run = await services.store.get_run(run_id)
    if run is None or run.project_id != principal.project_id:
        raise HTTPException(status_code=404, detail="run not found")
    if run.status in TERMINAL_STATUSES:
        raise HTTPException(status_code=409, detail=f"run already {run.status}")

    verified_observed = await _verified_project_ids(
        services.store, principal.project_id, body.observed_ids
    )
    answer = body.final_answer
    mentioned = list(dict.fromkeys(_EVIDENCE_ID_RE.findall(answer)))
    unverified_set = {mid for mid in mentioned if mid not in verified_observed}
    for req_unverified in body.unverified_ids:
        if req_unverified not in verified_observed:
            unverified_set.add(req_unverified)
    unverified_ids = sorted(unverified_set)
    for bad in unverified_ids:
        answer = answer.replace(bad, "unverified-source")

    try:
        seed_provenance = (
            ExecutionProvenance.model_validate(body.provenance)
            if body.provenance
            else ExecutionProvenance()
        )
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=redact_text(str(exc), 400)) from exc
    provenance = await harvest_provenance_from_tool_outputs(
        services.store,
        principal.project_id,
        seed=seed_provenance,
        sql_results=body.sql_results,
        doc_snippets=body.doc_snippets,
        verified_ids=verified_observed,
    )
    if unverified_ids and "unverified_claim" not in provenance.uncertainty_flags:
        provenance.uncertainty_flags.append("unverified_claim")

    persisted_views: list[ViewSpec] = []
    for raw_view in body.views:
        try:
            view = ViewSpec.model_validate(raw_view)
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=redact_text(str(exc), 400)) from exc
        safe_sources = [sid for sid in view.source_ids if sid in verified_observed]
        view = view.model_copy(update={"run_id": run_id, "source_ids": safe_sources})
        if await services.store.get_view(view.id, project_id=principal.project_id) is None:
            await services.store.add_view(view)
        persisted_views.append(view)

    # Also include views already persisted during /tools/execute for this run.
    all_views = await services.store.list_views(run_id)
    seen_view_ids = {v.id for v in persisted_views}
    for existing_view in all_views:
        if existing_view.id not in seen_view_ids:
            persisted_views.append(existing_view)

    # Guarantee >= 1 ViewSpec server-side when Harness emits none.
    if not persisted_views and services.settings.modular.agents.research.mandatory_visual_fallback:
        fallback_views = ensure_mandatory_view(
            existing_views=[],
            sql_results=body.sql_results,
            doc_snippets=body.doc_snippets,
            answer_markdown=answer,
            query=run.prompt,
            run_id=run_id,
            title_override=derive_safe_title(body.sql_results, body.doc_snippets),
        )
        for fv in fallback_views:
            await services.store.add_view(fv)
            persisted_views.append(fv)

    citations: list[Citation] = []
    for mid in mentioned:
        if mid in unverified_set:
            continue
        cit = await _resolve_citation(services.store, mid, principal.project_id)
        if cit is not None:
            citations.append(cit)

    bus = _bus(services)
    nodes_added = 0
    edges_added = 0
    parsed_triples: list[ExtractedTriple] = []
    onto_step_id = new_id("stp")
    onto_started = time.monotonic()
    await bus.publish(
        run_id,
        "step_started",
        {"step_id": onto_step_id, "kind": "synthesis", "label": "Extracting ontology graph"},
    )
    onto_status = "ok"
    onto_summary = "No new ontology triples"
    if body.ontology_triples:
        for raw_triple in body.ontology_triples:
            try:
                parsed_triples.append(ExtractedTriple.model_validate(raw_triple))
            except ValidationError as exc:
                await bus.publish(
                    run_id,
                    "step_completed",
                    {
                        "step_id": onto_step_id,
                        "status": "error",
                        "summary": "Invalid ontology triple payload",
                        "details": [],
                        "duration_ms": int((time.monotonic() - onto_started) * 1000),
                    },
                )
                raise HTTPException(status_code=422, detail=redact_text(str(exc), 400)) from exc
    else:
        snippet_text = "\n".join(
            str(d.get("snippet") or "")[:400] for d in body.doc_snippets[:5] if isinstance(d, dict)
        )
        combined = f"{answer}\n\n{snippet_text}".strip()
        if combined:
            pack = select_pack_for_query(run.prompt)
            max_triples = services.settings.modular.agents.ontology.max_triples_per_batch
            with usage_scope(
                services.store,
                project_id=principal.project_id,
                user_id=principal.sub,
                run_id=run_id,
            ):
                try:
                    parsed_triples = await asyncio.wait_for(
                        extract_triples_from_text(
                            combined,
                            llm=services.llm,
                            pack=pack,
                            max_triples=max_triples,
                        ),
                        timeout=45.0,
                    )
                except TimeoutError:
                    log.warning("ontology extraction timed out for %s after 45s", run_id)
                    onto_status = "skipped"
                    onto_summary = "Ontology extraction timed out (45s)"
                    parsed_triples = []

    if parsed_triples:
        source_id = next(iter(sorted(verified_observed)), run_id)
        nodes, edges = triples_to_ontology(
            parsed_triples, project_id=principal.project_id, source_id=source_id
        )
        if nodes:
            nodes_added, edges_added, total_nodes = await services.store.upsert_ontology_graph(
                principal.project_id, nodes, edges
            )
            onto_summary = f"Added {nodes_added} node(s), {edges_added} edge(s)"
            if nodes_added or edges_added:
                await bus.publish(
                    run_id,
                    "ontology_updated",
                    {
                        "nodes_added": nodes_added,
                        "edges_added": edges_added,
                        "total_nodes": total_nodes,
                    },
                )
    await bus.publish(
        run_id,
        "step_completed",
        {
            "step_id": onto_step_id,
            "status": onto_status,
            "summary": onto_summary,
            "details": [],
            "duration_ms": int((time.monotonic() - onto_started) * 1000),
        },
    )

    report_version: int | None = None
    blueprint_version: int | None = None
    diff_id: str | None = None
    if body.update_living_report:
        rpt_step_id = new_id("stp")
        rpt_started = time.monotonic()
        await bus.publish(
            run_id,
            "step_started",
            {"step_id": rpt_step_id, "kind": "synthesis", "label": "Reconciling living brief"},
        )
        rpt_summary = "Living brief unchanged"
        existing_report = await services.store.get_latest_report(principal.project_id)
        existing_bp = await services.store.get_report_blueprint(principal.project_id)
        proj_prefs = await services.store.get_runtime_settings(
            f"project:{principal.project_id}", "preferences"
        )
        draft_bp: ReportBlueprint | None = None
        if isinstance(proj_prefs.get("draft_blueprint"), dict):
            try:
                draft_bp = ReportBlueprint.model_validate(proj_prefs["draft_blueprint"])
            except ValidationError:
                draft_bp = None
        active_pack_id = str(
            proj_prefs.get("active_pack_id")
            or (existing_report.pack_id if existing_report else "general")
        )
        packs = await services.store.list_research_packs()
        active_pack = next((p for p in packs if p.pack_id == active_pack_id), None)
        max_slots = services.runtime_config.effective_limits().max_report_slots

        parsed_bundle: ReportReconciliationBundle | None = None
        if body.report_reconciliation:
            try:
                parsed_bundle = ReportReconciliationBundle.model_validate(body.report_reconciliation)
            except ValidationError:
                parsed_bundle = None
        extra_viz: list[RichVizSpec] = []
        for raw_rv in body.rich_viz_specs:
            try:
                extra_viz.append(RichVizSpec.model_validate(raw_rv))
            except ValidationError:
                continue

        onto_nodes = await services.store.list_ontology_nodes(principal.project_id)
        onto_edges = await services.store.list_ontology_edges(principal.project_id) if onto_nodes else []
        reconciled_report, reconciled_bp, diff, changed = reconcile_turn_into_report(
            project_id=principal.project_id,
            existing_report=existing_report,
            existing_blueprint=existing_bp,
            draft_blueprint=draft_bp,
            active_pack=active_pack,
            max_slots=max_slots,
            run_id=run_id,
            query=run.prompt,
            answer=answer,
            views=persisted_views,
            sql_results=body.sql_results,
            doc_snippets=body.doc_snippets,
            citations=citations,
            provenance=provenance,
            reconciliation=parsed_bundle,
            extra_rich_viz=extra_viz,
            verified_source_ids=verified_observed,
            ontology_nodes=[n.model_dump(mode="json") for n in onto_nodes[:25]],
            ontology_edges=[e.model_dump(mode="json") for e in onto_edges[:30]],
            trigger_reason=body.trigger_reason,
        )
        await services.store.save_report_with_blueprint_and_diff(
            reconciled_report,
            reconciled_bp,
            diff,
            changed_block_ids=changed,
            patch_summary=[
                {"op": "init" if existing_report is None else "reconcile", "slot_id": d.slot_id, "change_type": d.change_type}
                for d in diff.block_diffs
            ],
            run_id=run_id,
        )
        report_version = reconciled_report.version
        blueprint_version = reconciled_bp.version
        diff_id = diff.id if diff.block_diffs else None
        locked_count = sum(1 for d in diff.block_diffs if d.change_type == "locked_suggestion")
        if changed or locked_count:
            rpt_summary = diff.summary or f"Updated living brief v{report_version}"
            await bus.publish(
                run_id,
                "report_patched",
                {
                    "version": report_version,
                    "blueprint_version": blueprint_version,
                    "diff_id": diff_id,
                    "changed_block_ids": changed,
                    "locked_suggestion_count": locked_count,
                },
            )
        await bus.publish(
            run_id,
            "step_completed",
            {
                "step_id": rpt_step_id,
                "status": "ok",
                "summary": rpt_summary,
                "details": [],
                "duration_ms": int((time.monotonic() - rpt_started) * 1000),
            },
        )

    await services.store.update_run(
        run_id, status="completed", final_answer=answer, provenance=provenance
    )
    await bus.publish(
        run_id,
        "run_completed",
        {
            "final_answer": answer,
            "citations": [c.model_dump(mode="json") for c in citations],
            "unverified_ids": unverified_ids,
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
    return RunCommitResponse(
        run_id=run_id,
        final_answer=answer,
        view_spec_ids=[v.id for v in persisted_views],
        unverified_ids=unverified_ids,
        report_version=report_version,
        blueprint_version=blueprint_version,
        diff_id=diff_id,
        ontology_nodes_added=nodes_added,
        ontology_edges_added=edges_added,
    )


@router.get("/projects/{project_id}/intel", response_model=ProjectIntelSnapshot)
async def get_project_intel(
    project_id: str,
    services: ServicesDep,
    principal: InternalPrincipalDep,
) -> ProjectIntelSnapshot:
    """Return Tier-1 Project Intelligence snapshot scoped strictly to the JWT's `project_id`."""
    require_capability(principal, "intelligence:read")
    if project_id != principal.project_id:
        raise HTTPException(status_code=403, detail="project_id does not match principal token")

    project = await services.require_project(project_id)
    report = await services.store.get_latest_report(project_id)
    nodes = await services.store.list_ontology_nodes(project_id)
    edges = await services.store.list_ontology_edges(project_id) if nodes else []
    datasets = await services.store.list_datasets(project_id=project_id)
    documents = await services.store.list_documents(limit=40, project_id=project_id)
    semantic_entries = await services.store.list_semantic_entries(
        endorsed_only=True, project_id=project_id
    )
    semantic_md = "\n".join(
        f"- {e.name} [{e.kind}]: {e.description}"
        + (f" | SQL: {e.sql_expression}" if e.sql_expression else "")
        for e in semantic_entries[:30]
    )
    ws = await services.store.get_workspace_settings()
    proj_prefs = await services.store.get_runtime_settings(
        f"project:{project_id}", "preferences"
    )
    active_pack_id = str(proj_prefs.get("active_pack_id") or (report.pack_id if report else "general"))
    packs = await services.store.list_research_packs()
    matched_pack = next((p for p in packs if p.pack_id == active_pack_id), None)
    active_pack_dict = matched_pack.model_dump(mode="json") if matched_pack is not None else None

    top_nodes, top_edges, _ = rank_subgraph(nodes, edges, limit=15) if nodes else ([], [], 0)
    tier1_text, has_intel = await ContextManager(services.store).build_tier1(project_id)

    report_outline: dict[str, Any] | None = None
    covered_facets: list[str] = []
    max_slots = services.runtime_config.effective_limits().max_report_slots
    bp = await services.store.get_report_blueprint(project_id)
    if bp is None and isinstance(proj_prefs.get("draft_blueprint"), dict):
        try:
            bp = ReportBlueprint.model_validate(proj_prefs["draft_blueprint"])
        except ValidationError:
            bp = None
    if bp is None and report is not None:
        bp = infer_blueprint_from_existing_report(report, matched_pack, max_slots=max_slots)
    elif bp is None:
        bp = build_default_blueprint(
            matched_pack,
            report_id=f"pending_{project_id}",
            project_id=project_id,
            title=project.name,
            max_slots=max_slots,
        )

    if report is not None:
        covered_facets = list(report.covered_facets)
        report_outline = {
            "report_id": report.report_id,
            "title": report.title,
            "subject": report.subject,
            "pack_id": report.pack_id,
            "version": report.version,
            "blocks": [
                {"block_id": b.block_id, "slot_id": b.slot_id, "kind": str(b.kind), "title": b.title, "order": b.order, "locked": b.locked}
                for b in sorted(report.blocks, key=lambda item: item.order)
            ],
        }

    return ProjectIntelSnapshot(
        project_id=project_id,
        project_name=project.name,
        deployment_mode=services.settings.deployment_mode,
        report_outline=report_outline,
        covered_facets=covered_facets,
        top_nodes=[n.model_dump(mode="json") for n in top_nodes],
        top_edges=[e.model_dump(mode="json") for e in top_edges[:12]],
        datasets=[
            {
                "id": d.id,
                "name": d.name,
                "snapshot_id": d.active_snapshot_path,
                "row_count": d.row_count,
                "columns": [{"name": c.name, "dtype": c.dtype} for c in d.columns],
            }
            for d in datasets
        ],
        documents=[
            {
                "id": doc.id,
                "title": doc.title,
                "ingested_at": doc.ingested_at.isoformat(),
            }
            for doc in documents
        ],
        semantic_metrics_md=semantic_md,
        blueprint=bp.model_dump(mode="json"),
        active_pack=active_pack_dict,
        web_search_enabled=ws.web_search_enabled,
        has_project_intelligence=has_intel,
        tier1_text=tier1_text,
    )


@router.post("/llm/chat", response_model=InternalLlmChatResponse)
async def gateway_llm_chat(
    body: InternalLlmChatRequest,
    services: ServicesDep,
    principal: InternalPrincipalDep,
) -> InternalLlmChatResponse:
    """Zero-trust LLM completion gateway: decrypts keys & enforces SSRF strictly inside Core."""
    require_capability(principal, "research:run")
    limits = services.runtime_config.effective_limits()
    if services.settings.llm_provider == "mock" and not body.model_id:
        resp = await chat_with_options(
            services.llm, body.messages, body.tools, temperature=body.temperature
        )
        return InternalLlmChatResponse(
            content=resp.content,
            tool_calls=[
                InternalLlmToolCall(id=tc.id, name=tc.name, arguments=tc.arguments)
                for tc in resp.tool_calls
            ],
            prompt_tokens=resp.prompt_tokens,
            completion_tokens=resp.completion_tokens,
            cached_tokens=0,
            estimated_cost_usd=0.0,
            resolved_model_id=services.llm.model,
            provider_id="mock",
        )
    try:
        target = await resolve_model_target(
            services.store,
            services.settings,
            requested_model_id=body.model_id,
            user_id=principal.sub,
            user_role=principal.role,
            limits=limits,
            tier=body.tier,
        )
    except ModelNotAllowedError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ProviderNotConfiguredError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    timeout = float(body.timeout_seconds or limits.llm_timeout_seconds)
    transport = services.extras.get("llm_gateway_transport")
    resolver = services.extras.get("llm_gateway_resolver")
    try:
        return await execute_gateway_chat(
            target,
            messages=body.messages,
            tools=body.tools,
            temperature=body.temperature,
            timeout_seconds=timeout,
            allow_private_hosts=services.settings.allow_private_llm_hosts,
            transport=transport,
            resolver=resolver,
        )
    except LlmGatewayTimeoutError as exc:
        raise HTTPException(status_code=504, detail=str(exc)) from exc
    except LlmGatewayError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except Exception as exc:
        log.warning("LLM gateway request failed (%s)", type(exc).__name__)
        raise HTTPException(
            status_code=502, detail=redact_text(f"{type(exc).__name__}: {exc}", 300)
        ) from exc


@router.post("/auth/refresh", response_model=TokenRefreshResponse)
async def refresh_principal_token(
    services: ServicesDep,
    principal: InternalPrincipalDep,
) -> TokenRefreshResponse:
    """Re-mint a short-lived `X-Vernier-Principal` JWT for long-running runs."""
    effective_role: Role = principal.role
    if effective_role != "admin":
        override = await services.store.get_project_membership(
            principal.project_id, principal.sub
        )
        if override in ROLE_RANK:
            effective_role = cast(Role, override)

    ttl = services.settings.internal_jwt_ttl_seconds
    now = int(time.time())
    token = sign_principal_token(
        AuthPrincipal(subject=principal.sub, role=effective_role),
        services.settings,
        project_id=principal.project_id,
        run_id=principal.run_id,
        ttl_seconds=ttl,
        capabilities=capabilities_for_role(effective_role, services.settings),
    )
    return TokenRefreshResponse(
        token=token,
        expires_at=now + ttl,
        project_id=principal.project_id,
        role=effective_role,
        run_id=principal.run_id,
    )


@reissue_router.post("/auth/reissue", response_model=TokenRefreshResponse)
async def reissue_principal_token(
    body: TokenReissueRequest,
    services: ServicesDep,
    _settings: Annotated[object, Depends(require_service_token_strict)],
) -> TokenRefreshResponse:
    """Reissue a short-lived JWT after crash/PEL expiry (service-auth + active-run + sig check)."""
    del _settings
    try:
        ctx = verify_principal_token_for_reissue(
            body.expired_token, services.settings, max_age_seconds=86_400
        )
    except PrincipalTokenError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc

    run = await services.store.get_run(body.run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    if run.status not in {"queued", "running"}:
        raise HTTPException(status_code=409, detail=f"run is {run.status}, not active")
    if ctx.project_id != run.project_id or (ctx.run_id is not None and ctx.run_id != run.id):
        raise HTTPException(status_code=403, detail="expired token does not match active run")

    effective_role: Role = ctx.role
    if effective_role != "admin":
        override = await services.store.get_project_membership(run.project_id, ctx.sub)
        if override in ROLE_RANK:
            effective_role = cast(Role, override)

    ttl = services.settings.internal_jwt_ttl_seconds
    now = int(time.time())
    token = sign_principal_token(
        AuthPrincipal(subject=ctx.sub, role=effective_role),
        services.settings,
        project_id=run.project_id,
        run_id=run.id,
        ttl_seconds=ttl,
        capabilities=capabilities_for_role(effective_role, services.settings),
    )
    return TokenRefreshResponse(
        token=token,
        expires_at=now + ttl,
        project_id=run.project_id,
        role=effective_role,
        run_id=run.id,
    )


@router.post("/approvals", response_model=InternalApprovalResponse, status_code=201)
async def create_internal_approval(
    body: InternalApprovalCreateRequest,
    services: ServicesDep,
    principal: InternalPrincipalDep,
) -> InternalApprovalResponse:
    """Create a pending HITL approval bound to a server-computed SHA-256 `args_digest`."""
    require_capability(principal, "research:run")
    if principal.run_id and principal.run_id != body.run_id:
        raise HTTPException(status_code=404, detail="run not found")
    run = await services.store.get_run(body.run_id)
    if run is None or run.project_id != principal.project_id:
        raise HTTPException(status_code=404, detail="run not found")
    if body.action_plugin not in services.registry.actions:
        raise HTTPException(status_code=404, detail=f"unknown action: {body.action_plugin}")

    approval = ApprovalRequest(
        id=new_id("apr"),
        run_id=body.run_id,
        action_plugin=body.action_plugin,
        action_args=body.action_args,
        args_digest=canonical_args_digest(body.action_args),
        reason=body.reason,
        tool_call_id=body.tool_call_id,
        created_at=utcnow(),
    )
    await services.store.create_approval(approval)
    return _to_approval_response(approval)


@router.get("/approvals/{approval_id}", response_model=InternalApprovalResponse)
async def get_internal_approval(
    approval_id: str,
    services: ServicesDep,
    principal: InternalPrincipalDep,
) -> InternalApprovalResponse:
    """Fetch an approval's decision status and digest scoped strictly to `principal.project_id`."""
    require_capability(principal, "intelligence:read")
    approval = await services.store.get_approval(approval_id)
    if approval is None:
        raise HTTPException(status_code=404, detail="approval not found")
    run = await services.store.get_run(approval.run_id)
    if run is None or run.project_id != principal.project_id:
        raise HTTPException(status_code=404, detail="approval not found")
    if principal.run_id and approval.run_id != principal.run_id:
        raise HTTPException(status_code=404, detail="approval not found")
    return _to_approval_response(approval)


@router.post("/audit/events", status_code=status.HTTP_202_ACCEPTED)
async def append_internal_audit_event(
    body: InternalAuditRequest,
    services: ServicesDep,
    principal: InternalPrincipalDep,
) -> dict[str, str]:
    """Append an immutable audit event using verified JWT identity and project scope."""
    if body.action not in _VALID_AUDIT_ACTIONS:
        raise HTTPException(
            status_code=422,
            detail=f"unsupported audit action: {body.action}",
        )
    event = await record_audit_event(
        services.store,
        action=cast(AuditAction, body.action),
        actor_id=principal.sub,
        actor_role=principal.role,
        target_type=body.target_type,
        target_id=body.target_id,
        project_id=principal.project_id,
        outcome=cast(Literal["ok", "denied", "error"], body.outcome),
        details=body.details,
    )
    return {"status": "accepted", "event_id": event.event_id if event is not None else ""}

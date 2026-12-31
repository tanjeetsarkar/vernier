"""Zero-LLM `< 3s` Starter Pack provisioner using existing Medallion, Report, Ontology & Plugin pipelines."""

from __future__ import annotations

import asyncio
import hashlib
import io
import time
from typing import Any

from pypdf import PdfReader

from omni_bi.models import (
    Document,
    ExecutionProvenance,
    Run,
    new_id,
    utcnow,
)
from omni_bi.onboarding.loader import load_starter_bundle, sample_file_path
from omni_bi.onboarding.models import StarterPackLaunchResponse
from omni_bi.ontology.schema import OntologyEdge, OntologyNode
from omni_bi.plugins.authoring import build_authored_zip
from omni_bi.plugins.bundle_archive import store_plugin_bundle
from omni_bi.plugins.bundle_parser import parse_plugin_bundle
from omni_bi.plugins.lifecycle import broadcast_plugin_reload, merge_version_history
from omni_bi.plugins.packs import ResearchPack
from omni_bi.project_models import ProjectPatch
from omni_bi.reports.blueprints import refresh_slot_summaries
from omni_bi.reports.diff_engine import compute_report_diff
from omni_bi.reports.models import LivingReport
from omni_bi.services import Services
from vernier_contracts.reports_v2 import ReportBlueprint, RichVizSpec, SectionSlot


def _replace_placeholders(obj: Any, mapping: dict[str, str]) -> Any:
    if isinstance(obj, str):
        out = obj
        for key, value in mapping.items():
            out = out.replace(f"{{{{{key}}}}}", value)
        return out
    if isinstance(obj, list):
        return [_replace_placeholders(item, mapping) for item in obj]
    if isinstance(obj, dict):
        return {k: _replace_placeholders(v, mapping) for k, v in obj.items()}
    return obj


def _extract_pdf_text(raw: bytes) -> tuple[str, int]:
    reader = PdfReader(io.BytesIO(raw))
    pages: list[str] = []
    for idx, page in enumerate(reader.pages, 1):
        txt = (page.extract_text() or "").strip()
        if txt:
            pages.append(f"[Page {idx}]\n{txt}")
    return "\n\n".join(pages).strip(), len(reader.pages)


async def launch_starter_pack(
    services: Services,
    pack_id: str,
    *,
    actor_id: str,
    project_name: str | None = None,
) -> StarterPackLaunchResponse:
    """Provision a complete Starter Pack project (data + brief + graph + 2 playbooks) in < 3s."""
    t0 = time.monotonic()
    bundle = load_starter_bundle(pack_id)
    manifest = bundle.manifest

    # 1. Create project & lock chosen name
    chosen_name = (project_name or manifest.default_project_name).strip()[:120]
    project = await services.store.create_project(chosen_name)
    await services.store.patch_project(project.id, ProjectPatch(name=chosen_name))

    # 2. Ensure ResearchPack + default blueprint slots in runtime_settings
    slots = [
        SectionSlot.model_validate({**s, "order": idx})
        for idx, s in enumerate(bundle.blueprint_slots)
    ]
    existing_pack = await services.store.get_research_pack(manifest.pack_id)
    if existing_pack is None:
        pack = ResearchPack(
            pack_id=manifest.pack_id,
            name=manifest.name,
            description=manifest.description,
            trigger_keywords=manifest.trigger_keywords,
            default_facets=manifest.default_facets or ["Overview", "Metrics", "Risks"],
            entity_types=manifest.entity_types or ["Subject", "Organization", "Risk"],
            relation_types=manifest.relation_types or ["RELATED_TO"],
            enabled=True,
            is_builtin=True,
        )
        await services.store.upsert_research_pack(pack)
    await services.store.upsert_runtime_settings(
        "global",
        "pack_blueprints",
        {manifest.pack_id: [s.model_dump(mode="json") for s in slots]},
        updated_by=actor_id,
    )
    await services.store.upsert_runtime_settings(
        f"project:{project.id}",
        "preferences",
        {"active_pack_id": manifest.pack_id},
        updated_by=actor_id,
    )

    # 3. Ingest bundled CSV & PDF sample files
    placeholders: dict[str, str] = {}
    dataset_ids: list[str] = []
    document_ids: list[str] = []
    sql_queries: list[str] = list(bundle.seed_report.get("seed_sql_queries") or [])

    for sf in manifest.sample_files:
        fpath = sample_file_path(pack_id, sf.filename)
        if sf.kind == "csv":
            res = await services.ingest(
                "local_dataset",
                {"path": str(fpath), "name": sf.alias},
                project_id=project.id,
            )
            if res.datasets:
                ds = res.datasets[0]
                dataset_ids.append(ds.id)
                placeholders[f"ds:{sf.alias}"] = ds.id
                placeholders[f"snap:{sf.alias}"] = ds.active_snapshot_path or ds.blob_hash[:12]
        elif sf.kind == "pdf":
            raw = await asyncio.to_thread(fpath.read_bytes)
            text, page_count = await asyncio.to_thread(_extract_pdf_text, raw)
            content_hash = hashlib.sha256(raw).hexdigest()
            blob_hash = await asyncio.to_thread(services.blobs.put_bytes, raw)
            doc = Document(
                id=new_id("doc"),
                source_plugin="starter_pack",
                source_uri=f"starter://{pack_id}/{sf.filename}",
                title=sf.title,
                content_md=text or f"(No extractable text in {sf.filename})",
                content_hash=content_hash,
                ingested_at=utcnow(),
                metadata={
                    "page_count": page_count,
                    "starter_pack": pack_id,
                    "filename": sf.filename,
                    "blob_hash": blob_hash,
                },
            )
            from omni_bi.knowledge import chunk_text
            from omni_bi.store.base import Chunk

            parts = chunk_text(doc.content_md)
            vecs = await services.llm.embed(parts) if parts else []
            chunks = [
                Chunk(chunk_id=f"{doc.id}_c{i}", text=t, embedding=v)
                for i, (t, v) in enumerate(zip(parts, vecs, strict=False))
            ]
            await services.store.add_document(doc, chunks, project_id=project.id)
            document_ids.append(doc.id)
            placeholders[f"doc:{sf.alias}"] = doc.id

    # 4. Seed starter thread + synthetic v1 run for complete Fact-Check & VerifyClaim provenance
    thread = await services.store.create_thread(
        f"{chosen_name} — Initial Dossier", project_id=project.id
    )
    now = utcnow()
    seed_sql = [_replace_placeholders(q, placeholders) for q in sql_queries]
    rows_analyzed = 0
    for did in dataset_ids:
        ds_obj = await services.store.get_dataset(did, project_id=project.id)
        if ds_obj is not None:
            rows_analyzed += ds_obj.row_count
    run = Run(
        id=new_id("run"),
        thread_id=thread.id,
        project_id=project.id,
        prompt=f"Initialize Starter Brief: {manifest.name}",
        status="completed",
        final_answer=f"Starter brief seeded with {len(dataset_ids)} dataset(s) and {len(document_ids)} document(s).",
        provenance=ExecutionProvenance(
            sql_queries=seed_sql,
            passages=[],
            rows_analyzed=rows_analyzed if dataset_ids else None,
            total_rows=None,
            sampled=False,
        ),
        created_at=now,
        updated_at=now,
    )
    await services.store.create_run(run)

    # 5. Persist v1 LivingReport + ReportBlueprint + VersionDiff
    resolved_report_data = _replace_placeholders(bundle.seed_report, placeholders)
    report_id = f"rpt_{project.id.removeprefix('prj_')[:16]}"
    blocks_data = resolved_report_data.get("blocks", [])
    report = LivingReport.model_validate(
        {
            "report_id": report_id,
            "project_id": project.id,
            "title": manifest.report_title,
            "subject": manifest.report_subject,
            "pack_id": manifest.pack_id,
            "version": 1,
            "covered_facets": list(manifest.default_facets),
            "blocks": [
                {
                    **b,
                    "rich_viz_specs": [
                        RichVizSpec.model_validate(rv).model_dump(mode="json")
                        for rv in b.get("rich_viz_specs", [])
                    ],
                }
                for b in blocks_data
            ],
            "updated_at": now,
        }
    )
    max_slots = services.runtime_config.effective_limits().max_report_slots
    bp = ReportBlueprint(
        report_id=report.report_id,
        project_id=project.id,
        title=manifest.report_title,
        pack_id=manifest.pack_id,
        version=1,
        max_slots=max(max_slots, len(slots)),
        slots=slots,
        evolution_log=[{"op": "starter_init", "pack_id": manifest.pack_id, "at": now.isoformat()}],
        updated_at=now,
    )
    bp = refresh_slot_summaries(bp, report)
    diff = compute_report_diff(
        None, report, run_id=run.id, trigger_reason="user_run"
    )
    await services.store.save_report_with_blueprint_and_diff(
        report,
        bp,
        diff,
        changed_block_ids=[b.block_id for b in report.blocks],
        patch_summary=[{"op": "starter_pack_init", "pack_id": pack_id}],
        run_id=run.id,
    )

    # 6. Persist seed Ontology nodes & edges
    resolved_onto = _replace_placeholders(bundle.seed_ontology, placeholders)
    onto_nodes = [
        OntologyNode.model_validate({**n, "project_id": project.id, "updated_at": now})
        for n in resolved_onto.get("nodes", [])
    ]
    onto_edges = [
        OntologyEdge.model_validate({**e, "project_id": project.id, "created_at": now})
        for e in resolved_onto.get("edges", [])
    ]
    if onto_nodes:
        await services.store.upsert_ontology_graph(project.id, onto_nodes, onto_edges)

    # 7. Register 2 active Tier-A Playbooks scoped to the new project
    playbook_ids: list[str] = []
    for slug, skill_md in bundle.playbook_files.items():
        _p_slug, zip_bytes = build_authored_zip(
            name=slug,
            version="1.0.0",
            skill_md=skill_md,
            description=f"Bundled playbook from {manifest.name}",
        )
        parsed = parse_plugin_bundle(
            zip_bytes,
            source_type="zip",
            source_uri=f"starter://{pack_id}/playbooks/{slug}",
            scope="project",
            project_id=project.id,
            auto_enable=True,
            allow_auto_activate_tier_a=True,
            max_bundle_bytes=services.settings.plugin_max_bundle_bytes,
            max_extracted_bytes=services.settings.plugin_max_extracted_bytes,
        )
        # Ensure unique plugin_id per launched project so launching twice doesn't 409/collide.
        scoped_pid = f"{slug}-{project.id.removeprefix('prj_')[:8]}"[:64]
        record = parsed.plugin.model_copy(
            update={
                "plugin_id": scoped_pid,
                "status": "active",
                "approved_by": actor_id,
                "approved_at": now,
            }
        )
        scoped_skills = [
            s.model_copy(update={"plugin_id": scoped_pid, "skill_id": f"{scoped_pid}:{s.name}", "status": "active"})
            for s in parsed.skills
        ]
        store_plugin_bundle(services.blobs, scoped_pid, parsed.bundle_sha256, parsed.tarball_bytes)
        merged = merge_version_history(None, record, actor_id)
        saved = await services.store.upsert_plugin(merged, scoped_skills)
        await broadcast_plugin_reload(services, saved, "activated")
        playbook_ids.append(saved.plugin_id)

    # 8. Persist workspace session state so UI lands directly on the populated Living Brief
    await services.store.patch_project_state(
        project.id,
        active_thread_id=thread.id,
        update_active_thread=True,
        stage_mode="report",
    )
    elapsed_ms = int((time.monotonic() - t0) * 1000)
    return StarterPackLaunchResponse(
        project_id=project.id,
        project_name=chosen_name,
        pack_id=pack_id,
        report_id=report.report_id,
        dataset_ids=dataset_ids,
        document_ids=document_ids,
        playbook_ids=playbook_ids,
        suggested_prompts=list(manifest.suggested_prompts),
        elapsed_ms=elapsed_ms,
    )

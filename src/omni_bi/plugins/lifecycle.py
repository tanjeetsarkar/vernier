"""Lifecycle helpers for runtime plugins: history, pending upgrades, reload pub/sub, and diffs."""

from __future__ import annotations

import difflib
import logging
from datetime import UTC, datetime
from typing import Any

from omni_bi.plugins.bundle_importer import load_plugin_bundle, parse_plugin_bundle
from omni_bi.plugins.skill_models import (
    PluginRecord,
    PluginReloadEvent,
    PluginVersionHistoryEntry,
    ReloadAction,
    SkillDiffResponse,
    SkillOrigin,
    SkillSpec,
    SkillVersion,
)
from omni_bi.services import Services
from omni_bi.store.redis_setup import CHANNEL_PLUGINS_RELOADED

log = logging.getLogger(__name__)


async def broadcast_plugin_reload(
    services: Services, record: PluginRecord, action: ReloadAction
) -> None:
    event = PluginReloadEvent(
        plugin_id=record.plugin_id,
        bundle_sha256=record.active_sha256,
        version=record.active_version,
        status=record.status,
        action=action,
        ts=datetime.now(UTC),
    )
    publish_control = getattr(services.bus, "publish_control", None)
    if callable(publish_control):
        try:
            await publish_control(CHANNEL_PLUGINS_RELOADED, event)  # type: ignore[misc]
        except Exception as exc:
            log.warning("Failed publishing plugin reload event for %s: %s", record.plugin_id, exc)


def merge_version_history(
    existing: PluginRecord | None,
    new_record: PluginRecord,
    actor_id: str,
) -> PluginRecord:
    history: list[dict[str, Any]] = []
    if existing is not None:
        raw_hist = existing.manifest.raw_manifest.get("version_history")
        if isinstance(raw_hist, list):
            history = [dict(h) for h in raw_hist if isinstance(h, dict)]
        if not any(h.get("bundle_sha256") == existing.active_sha256 for h in history):
            history.append(
                PluginVersionHistoryEntry(
                    version=existing.active_version,
                    bundle_sha256=existing.active_sha256,
                    installed_at=existing.updated_at,
                    installed_by=existing.approved_by or "system",
                ).model_dump(mode="json")
            )
    if not any(h.get("bundle_sha256") == new_record.active_sha256 for h in history):
        history.append(
            PluginVersionHistoryEntry(
                version=new_record.active_version,
                bundle_sha256=new_record.active_sha256,
                installed_at=new_record.updated_at,
                installed_by=actor_id,
            ).model_dump(mode="json")
        )
    merged_raw = dict(new_record.manifest.raw_manifest)
    merged_raw["version_history"] = history[-20:]
    return new_record.model_copy(
        update={
            "manifest": new_record.manifest.model_copy(update={"raw_manifest": merged_raw}),
            "created_at": existing.created_at if existing is not None else new_record.created_at,
        }
    )


def stage_pending_upgrade(
    existing: PluginRecord,
    candidate: PluginRecord,
    candidate_skills: list[SkillSpec],
    actor_id: str,
) -> PluginRecord:
    """Keep the active version serving while recording an unapproved upgrade for `/approve`."""
    now = datetime.now(UTC)
    merged_raw = dict(existing.manifest.raw_manifest)
    history: list[dict[str, Any]] = []
    if isinstance(merged_raw.get("version_history"), list):
        history = [dict(h) for h in merged_raw["version_history"] if isinstance(h, dict)]
    if not any(h.get("bundle_sha256") == existing.active_sha256 for h in history):
        history.append(
            PluginVersionHistoryEntry(
                version=existing.active_version,
                bundle_sha256=existing.active_sha256,
                installed_at=existing.updated_at,
                installed_by=existing.approved_by or "system",
            ).model_dump(mode="json")
        )
    merged_raw["version_history"] = history[-20:]
    merged_raw["pending_upgrade"] = {
        "version": candidate.active_version,
        "bundle_sha256": candidate.active_sha256,
        "trust_tier": candidate.trust_tier,
        "source_uri": candidate.source_uri,
        "submitted_by": actor_id,
        "submitted_at": now.isoformat(),
        "skills_preview": [
            {"skill_id": s.skill_id, "name": s.name, "skill_md": s.skill_md}
            for s in candidate_skills
        ],
    }
    return existing.model_copy(
        update={
            "manifest": existing.manifest.model_copy(update={"raw_manifest": merged_raw}),
            "updated_at": now,
        }
    )


def promote_pending_upgrade(
    services: Services,
    record: PluginRecord,
    *,
    approver_id: str,
) -> tuple[PluginRecord, list[SkillSpec]] | None:
    """Reparse and promote a staged `pending_upgrade` tarball to active."""
    pending = record.manifest.raw_manifest.get("pending_upgrade")
    if not isinstance(pending, dict):
        return None
    sha = str(pending.get("bundle_sha256") or "")
    if not sha:
        return None
    tarball = load_plugin_bundle(services.blobs, record.plugin_id, sha)
    reparsed = parse_plugin_bundle(
        tarball,
        source_type=record.source_type,
        source_uri=pending.get("source_uri") or record.source_uri,
        scope=record.scope,
        project_id=record.project_id,
        max_bundle_bytes=services.settings.plugin_max_bundle_bytes,
        max_extracted_bytes=services.settings.plugin_max_extracted_bytes,
    )
    now = datetime.now(UTC)
    promoted = merge_version_history(record, reparsed.plugin, approver_id)
    cleaned_raw = dict(promoted.manifest.raw_manifest)
    cleaned_raw.pop("pending_upgrade", None)
    promoted = promoted.model_copy(
        update={
            "plugin_id": record.plugin_id,
            "status": "active",
            "approved_by": approver_id,
            "approved_at": now,
            "updated_at": now,
            "manifest": promoted.manifest.model_copy(update={"raw_manifest": cleaned_raw}),
        }
    )
    active_skills = [s.model_copy(update={"status": "active"}) for s in reparsed.skills]
    return promoted, active_skills


def build_skill_diff(record: PluginRecord, skills: list[SkillSpec]) -> SkillDiffResponse:
    """Compute a unified Markdown diff and `SkillVersion` history for review in the UI."""
    raw = record.manifest.raw_manifest
    primary_skill = skills[0] if skills else None
    skill_id = primary_skill.skill_id if primary_skill else record.plugin_id
    origin: SkillOrigin = primary_skill.origin if primary_skill else "installed"
    base_md = ""
    proposed_md = primary_skill.skill_md if primary_skill else ""
    trigger = str(raw.get("trigger") or "")
    evidence = [str(e) for e in raw.get("evidence_run_ids", []) if isinstance(e, str)]

    pending = raw.get("pending_upgrade")
    if isinstance(pending, dict):
        base_md = primary_skill.skill_md if primary_skill else ""
        preview = pending.get("skills_preview")
        if isinstance(preview, list) and preview and isinstance(preview[0], dict):
            proposed_md = str(preview[0].get("skill_md") or "")
            trigger = f"pending_upgrade:{pending.get('version', '')}"
    elif isinstance(raw.get("base_skill_md"), str):
        base_md = raw["base_skill_md"]

    diff_lines = difflib.unified_diff(
        base_md.splitlines(),
        proposed_md.splitlines(),
        fromfile=f"a/{skill_id}/SKILL.md",
        tofile=f"b/{skill_id}/SKILL.md",
        lineterm="",
    )
    versions: list[SkillVersion] = []
    hist = raw.get("version_history")
    if isinstance(hist, list):
        for entry in hist:
            if isinstance(entry, dict) and entry.get("bundle_sha256"):
                sha = str(entry["bundle_sha256"])
                raw_ts = entry.get("installed_at")
                try:
                    ts = (
                        datetime.fromisoformat(str(raw_ts))
                        if raw_ts
                        else record.updated_at
                    )
                except ValueError:
                    ts = record.updated_at
                versions.append(
                    SkillVersion(
                        skill_id=skill_id,
                        version=str(entry.get("version") or record.active_version),
                        bundle_sha256=sha,
                        status="active" if sha == record.active_sha256 else "deprecated",
                        updated_at=ts,
                    )
                )
    return SkillDiffResponse(
        plugin_id=record.plugin_id,
        skill_id=skill_id,
        origin=origin,
        status=record.status,
        base_md=base_md,
        proposed_md=proposed_md,
        unified_diff="\n".join(diff_lines),
        trigger=trigger,
        evidence_run_ids=evidence,
        versions=versions,
    )

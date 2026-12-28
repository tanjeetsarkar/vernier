"""Phase 4 tests: agentskills.io SKILL.md parsing, variable substitution, and tool intersection."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path
from typing import Any, cast

from omni_bi.plugins.bundle_importer import parse_plugin_bundle
from vernier_harness.permission import PermissionGate
from vernier_harness.pg_store import HarnessPgStore, SkillIndexEntry
from vernier_harness.skills_runtime import SkillRegistryCache, substitute_plugin_vars
from vernier_harness.tools import CoreRpcClient


def _zip(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for k, v in entries.items():
            zf.writestr(k, v)
    return buf.getvalue()


def test_agentskills_root_declarative_and_var_substitution() -> None:
    archive = _zip(
        {
            "SKILL.md": (
                b"---\n"
                b"name: kpi-glossary\n"
                b"description: Explain company KPI definitions.\n"
                b"allowed-tools: list_sources doc_search\n"
                b"---\n"
                b"See ${CLAUDE_SKILL_DIR}/references/metrics.md under ${CLAUDE_PLUGIN_ROOT}.\n"
            ),
            "references/metrics.md": b"ARR = MRR * 12",
            "references/huge.md": b"X" * 120_000,
        }
    )
    # Default: stays draft
    res_draft = parse_plugin_bundle(archive, source_type="zip", auto_enable=True, allow_auto_activate_tier_a=False)
    assert res_draft.plugin.trust_tier == "tier_a_declarative"
    assert res_draft.plugin.status == "draft"

    # Opt-in Tier A auto-activate
    res_active = parse_plugin_bundle(archive, source_type="zip", auto_enable=True, allow_auto_activate_tier_a=True)
    assert res_active.plugin.status == "active"
    assert res_active.skills[0].allowed_tools == ["list_sources", "doc_search"]

    sha = res_active.bundle_sha256
    sub = substitute_plugin_vars(
        "${CLAUDE_PLUGIN_ROOT} | ${CLAUDE_SKILL_DIR}/references/metrics.md",
        "kpi-glossary",
        sha,
        "skills/sub",
    )
    assert f"/plugins/kpi-glossary/{sha}" in sub
    assert f"/plugins/kpi-glossary/{sha}/skills/sub/references/metrics.md" in sub


async def test_read_skill_file_bounds_and_permission_intersection(tmp_path: Path) -> None:
    archive = _zip(
        {
            "SKILL.md": (
                b"---\n"
                b"name: kpi-glossary\n"
                b"description: KPI helper\n"
                b"allowed-tools: [list_sources]\n"
                b"---\n"
                b"Read ${CLAUDE_SKILL_DIR}/references/metrics.md"
            ),
            "references/metrics.md": b"ARR = MRR * 12",
            "references/huge.md": b"X" * 120_000,
        }
    )
    parsed = parse_plugin_bundle(archive, source_type="zip", auto_enable=True, allow_auto_activate_tier_a=True)
    skill = parsed.skills[0]
    entry = SkillIndexEntry(
        skill_id=skill.skill_id,
        plugin_id=skill.plugin_id,
        name=skill.name,
        description=skill.description,
        bundle_sha256=skill.bundle_sha256,
        allowed_tools=skill.allowed_tools,
        skill_md=skill.skill_md,
        resources=skill.resources,
        trust_tier=parsed.plugin.trust_tier,
        plugin_status="active",
        manifest_json=parsed.plugin.manifest.model_dump(mode="json"),
    )

    class _FakePg:
        async def list_active_skills(self, project_id: str) -> list[SkillIndexEntry]:
            del project_id
            return [entry]

    class _FakeRpc:
        async def fetch_plugin_bundle(self, plugin_id: str, sha: str) -> bytes:
            assert plugin_id == "kpi-glossary" and sha == parsed.bundle_sha256
            return parsed.tarball_bytes

    cache = SkillRegistryCache(pg=cast(HarnessPgStore, _FakePg()), cache_dir=tmp_path / "cache")
    rpc = cast(CoreRpcClient, _FakeRpc())
    pins = {skill.plugin_id: skill.bundle_sha256}

    loaded, loaded_entry = await cache.load_skill(
        skill.skill_id, project_id="prj_default", bundle_pins=pins, rpc=rpc
    )
    assert loaded["ok"] is True and loaded_entry is not None
    assert f"/plugins/kpi-glossary/{parsed.bundle_sha256}/references/metrics.md" in loaded["skill_md"]

    ok_ref = await cache.read_skill_file(
        skill.skill_id, "references/metrics.md", project_id="prj_default", bundle_pins=pins, rpc=rpc
    )
    assert ok_ref["ok"] is True and "ARR = MRR * 12" in ok_ref["content"]

    trav = await cache.read_skill_file(
        skill.skill_id, "../../etc/passwd", project_id="prj_default", bundle_pins=pins, rpc=rpc
    )
    assert trav["ok"] is False

    too_big = await cache.read_skill_file(
        skill.skill_id, "references/huge.md", project_id="prj_default", bundle_pins=pins, rpc=rpc
    )
    assert too_big["ok"] is False and "100 KB" in too_big["error"]

    # Strict intersection: skill cannot widen capability or add unlisted tools
    gate = PermissionGate(capabilities=["research:run"], action_names=set())
    gate.restrict_to_skill_tools(["list_sources", "doc_search"])
    assert gate.evaluate("list_sources", {}).decision == "ALLOW"
    assert gate.evaluate("duckdb_sql", {}).decision == "DENY"
    gate.restrict_to_skill_tools(["list_sources"])
    assert gate.evaluate("doc_search", {}).decision == "DENY"
    assert gate.evaluate("list_sources", {}).decision == "ALLOW"

    # Script run rejected for Tier A declarative plugins
    assert gate.can_run_sandbox_script(trust_tier="tier_a_declarative", plugin_status="active").decision == "DENY"
    assert gate.can_run_sandbox_script(trust_tier="tier_b_sandbox", plugin_status="draft").decision == "DENY"
    assert gate.can_run_sandbox_script(trust_tier="tier_b_sandbox", plugin_status="active").decision == "ALLOW"

    # Avoid unused Any import warning
    _: Any = loaded


async def test_load_skill_returns_pinned_frontmatter_and_resources(tmp_path: Path) -> None:
    v1_zip = _zip(
        {
            "SKILL.md": (
                b"---\n"
                b"name: kpi-glossary\n"
                b"description: v1\n"
                b"allowed-tools: [list_sources]\n"
                b"---\n"
                b"V1 body\n"
            ),
            "references/v1_only.md": b"old",
        }
    )
    v2_zip = _zip(
        {
            "SKILL.md": (
                b"---\n"
                b"name: kpi-glossary\n"
                b"description: v2\n"
                b"allowed-tools: [list_sources, duckdb_sql]\n"
                b"---\n"
                b"V2 body\n"
            ),
            "references/v2_only.md": b"new",
        }
    )
    v1 = parse_plugin_bundle(v1_zip, source_type="zip", auto_enable=True, allow_auto_activate_tier_a=True)
    v2 = parse_plugin_bundle(v2_zip, source_type="zip", auto_enable=True, allow_auto_activate_tier_a=True)
    entry_v2 = SkillIndexEntry(
        skill_id=v2.skills[0].skill_id,
        plugin_id=v2.skills[0].plugin_id,
        name=v2.skills[0].name,
        description=v2.skills[0].description,
        bundle_sha256=v2.bundle_sha256,
        allowed_tools=v2.skills[0].allowed_tools,
        skill_md=v2.skills[0].skill_md,
        resources=v2.skills[0].resources,
        trust_tier="tier_a_declarative",
        plugin_status="active",
        manifest_json=v2.plugin.manifest.model_dump(mode="json"),
    )

    class _FakePg:
        async def list_active_skills(self, project_id: str) -> list[SkillIndexEntry]:
            del project_id
            return [entry_v2]

    class _FakeRpc:
        async def fetch_plugin_bundle(self, plugin_id: str, sha: str) -> bytes:
            assert plugin_id == "kpi-glossary" and sha == v1.bundle_sha256
            return v1.tarball_bytes

    cache = SkillRegistryCache(pg=cast(HarnessPgStore, _FakePg()), cache_dir=tmp_path / "cache")
    res, pinned_tools = await cache.load_skill(
        entry_v2.skill_id,
        project_id="prj_default",
        bundle_pins={"kpi-glossary": v1.bundle_sha256},
        rpc=cast(CoreRpcClient, _FakeRpc()),
    )
    assert res["ok"] is True
    assert "V1 body" in res["skill_md"]
    assert res["allowed_tools"] == ["list_sources"]
    assert pinned_tools == ["list_sources"]
    assert res["resources"] == ["references/v1_only.md"]

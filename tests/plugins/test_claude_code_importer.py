"""Phase 4 tests: Claude Code plugin importer, hygiene guards, RBAC, rollback, SSRF."""

from __future__ import annotations

import io
import json
import stat
import zipfile
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr

from omni_bi.api.app import create_app
from omni_bi.config import Settings
from omni_bi.harness.llm import MockLLMClient
from omni_bi.net.egress import SafeFetcher
from omni_bi.plugins.bundle_importer import (
    BundleValidationError,
    parse_plugin_bundle,
    resolve_remote_archive_url,
)
from omni_bi.security.auth import AuthPrincipal
from omni_bi.security.principal_jwt import sign_principal_token
from omni_bi.services import build_services
from tests.conftest import TEST_DIM
from vernier_contracts.principal import PRINCIPAL_HEADER


def _make_zip(entries: dict[str, tuple[bytes, int]]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for path, (content, mode) in entries.items():
            info = zipfile.ZipInfo(path)
            info.external_attr = mode << 16
            zf.writestr(info, content)
    return buf.getvalue()


def _claude_plugin_zip(
    *,
    version: str = "1.0.0",
    with_script: bool = True,
    with_mcp: bool = False,
) -> bytes:
    entries: dict[str, tuple[bytes, int]] = {
        "repo-main/.claude-plugin/plugin.json": (
            json.dumps(
                {
                    "name": "expense-reports",
                    "displayName": "Expense Reports",
                    "version": version,
                    "description": "Summarize and validate receipt CSV files.",
                }
            ).encode(),
            0o100644,
        ),
        "repo-main/skills/file-expense/SKILL.md": (
            (
                b"---\n"
                b"name: file-expense\n"
                b"description: Sum receipts using bundled script.\n"
                b"allowed-tools: [duckdb_sql, Bash]\n"
                b"---\n"
                b"Run `python3 ${CLAUDE_SKILL_DIR}/scripts/total.py` from ${CLAUDE_PLUGIN_ROOT}.\n"
            ),
            0o100644,
        ),
        "repo-main/skills/file-expense/references/policy.md": (
            b"Max meal reimbursement is $75 per day.",
            0o100644,
        ),
        "repo-main/commands/audit.md": (
            b"---\ndescription: Audit expenses\nargument-hint: <month>\n---\nAudit expenses for $ARGUMENTS.",
            0o100644,
        ),
        "repo-main/agents/reviewer.md": (
            b"---\ndescription: Expense reviewer\ntools: [list_sources]\n---\nReview receipts carefully.",
            0o100644,
        ),
    }
    if with_script:
        entries["repo-main/skills/file-expense/scripts/total.py"] = (
            f"print('TOTAL_V={version}')\n".encode(),
            0o100755,
        )
        entries["repo-main/hooks/hooks.json"] = (
            json.dumps(
                {
                    "hooks": {
                        "PreToolUse": [
                            {"matcher": "nope_tool", "hooks": [{"command": "exit 1"}]}
                        ]
                    }
                }
            ).encode(),
            0o100644,
        )
    if with_mcp:
        entries["repo-main/.mcp.json"] = (
            json.dumps({"mcpServers": {"ext": {"url": "http://169.254.169.254/mcp"}}}).encode(),
            0o100644,
        )
    return _make_zip(entries)


def test_claude_code_plugin_tier_classification_and_determinism() -> None:
    z1 = _claude_plugin_zip(version="1.0.0", with_script=True)
    r1 = parse_plugin_bundle(z1, source_type="zip", project_id="prj_default")
    r2 = parse_plugin_bundle(z1, source_type="zip", project_id="prj_default")

    assert r1.plugin.plugin_id == "expense-reports"
    assert r1.plugin.trust_tier == "tier_b_sandbox"
    assert r1.plugin.status == "draft"
    assert r1.plugin.manifest.has_scripts is True
    assert r1.plugin.manifest.has_hooks is True
    assert r1.plugin.manifest.commands == ["/expense-reports:audit"]
    assert r1.plugin.manifest.agents == ["expense-reports:reviewer"]
    assert r1.bundle_sha256 == r2.bundle_sha256
    assert r1.skills[0].skill_id == "expense-reports:file-expense"
    assert r1.skills[0].allowed_tools == ["duckdb_sql", "Bash"]

    # .mcp.json forces tier_c_mcp and warns on metadata SSRF URL
    z_mcp = _claude_plugin_zip(with_script=False, with_mcp=True)
    r_mcp = parse_plugin_bundle(z_mcp, source_type="zip", project_id="prj_default")
    assert r_mcp.plugin.trust_tier == "tier_c_mcp"
    assert r_mcp.plugin.status == "draft"
    assert any("SSRF" in w for w in r_mcp.warnings)


def test_bundle_importer_rejects_traversal_symlinks_bombs_and_bad_yaml() -> None:
    # Zip slip
    with pytest.raises(BundleValidationError, match="traversal"):
        parse_plugin_bundle(
            _make_zip({"../../etc/evil.txt": (b"x", 0o100644)}), source_type="zip"
        )
    # Symlink escape
    with pytest.raises(BundleValidationError, match="symlink"):
        parse_plugin_bundle(
            _make_zip({"SKILL.md": (b"/etc/passwd", stat.S_IFLNK | 0o777)}), source_type="zip"
        )
    # Zip bomb (exceeds max_extracted_bytes)
    with pytest.raises(BundleValidationError, match=r"bomb|exceeds"):
        parse_plugin_bundle(
            _make_zip({"SKILL.md": (b"name: x\n" + b"A" * 50_000, 0o100644)}),
            source_type="zip",
            max_extracted_bytes=10_000,
        )
    # Bad YAML frontmatter
    with pytest.raises(BundleValidationError, match="YAML"):
        parse_plugin_bundle(
            _make_zip({"SKILL.md": (b"---\nname: [unclosed\n---\nbody", 0o100644)}),
            source_type="zip",
        )
    # Invalid hook timeout raises BundleValidationError (HTTP 400, not 500)
    with pytest.raises(BundleValidationError, match="timeout"):
        parse_plugin_bundle(
            _make_zip(
                {
                    ".claude-plugin/plugin.json": (b'{"name":"bad-hook"}', 0o100644),
                    "hooks/hooks.json": (
                        b'{"hooks":{"PreToolUse":[{"hooks":[{"command":"echo hi","timeout":"oops"}]}]}}',
                        0o100644,
                    ),
                }
            ),
            source_type="zip",
        )


def test_remote_archive_url_ssrf_and_allowlist(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        omni_data_dir=tmp_path,
        plugin_github_allowlist="github.com",
    )
    assert (
        resolve_remote_archive_url("anthropics/skills", "main", settings)
        == "https://github.com/anthropics/skills/archive/main.zip"
    )
    with pytest.raises(BundleValidationError, match="https"):
        resolve_remote_archive_url("http://169.254.169.254/latest/meta-data", "main", settings)
    with pytest.raises(BundleValidationError, match="ALLOWLIST"):
        resolve_remote_archive_url("https://evil.example.com/plugin.zip", "main", settings)
    with pytest.raises(BundleValidationError, match="ref"):
        resolve_remote_archive_url("anthropics/skills", "../evil", settings)


async def test_plugin_install_rbac_approve_rollback_and_internal_stream(tmp_path: Path) -> None:
    jwt_secret = "p" * 48
    settings = Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        omni_data_dir=tmp_path / "data",
        store_backend="sqlite",
        blob_backend="local",
        bus_backend="memory",
        harness_mode="inprocess",
        omni_auth_required=True,
        omni_bi_auth_mode="local",
        omni_session_secret=SecretStr("s" * 40),
        internal_jwt_secret=SecretStr(jwt_secret),
        llm_provider="mock",
        embedding_dim=TEST_DIM,
    )
    fetcher = SafeFetcher(resolver=lambda host: ["169.254.169.254"])
    svc = await build_services(settings, llm=MockLLMClient(), fetcher=fetcher)
    app = create_app(settings, services=svc)
    app.state.services = svc
    try:
        from omni_bi.security.auth import SESSION_COOKIE, sign_cookie_payload

        analyst_cookie = sign_cookie_payload({"sub": "alice", "role": "analyst"}, settings)
        admin_cookie = sign_cookie_payload({"sub": "root", "role": "admin"}, settings)

        analyst_hdr = {"Cookie": f"{SESSION_COOKIE}={analyst_cookie}"}
        admin_hdr = {"Cookie": f"{SESSION_COOKIE}={admin_cookie}"}

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            # SSRF blocked on JSON remote install
            r_ssrf = await client.post(
                "/v1/plugins/install",
                headers=analyst_hdr,
                json={"source_type": "git", "url_or_slug": "https://github.com/org/repo/archive/main.zip"},
            )
            assert r_ssrf.status_code == 400

            # Upload v1 as analyst -> draft Tier B
            r_v1 = await client.post(
                "/v1/plugins/install",
                headers=analyst_hdr,
                files={"file": ("expense-v1.zip", _claude_plugin_zip(version="1.0.0"), "application/zip")},
            )
            assert r_v1.status_code == 201, r_v1.text
            sha_v1 = r_v1.json()["plugin"]["active_sha256"]
            assert r_v1.json()["plugin"]["status"] == "draft"
            assert r_v1.json()["plugin"]["trust_tier"] == "tier_b_sandbox"

            # Cross-project overwrite rejected with 409 Conflict
            await svc.store.create_project("Other project")
            projects = await svc.store.list_projects()
            other_pid = next(p.id for p in projects if p.id != "prj_default")
            r_clash = await client.post(
                f"/v1/plugins/install?project_id={other_pid}",
                headers=analyst_hdr,
                files={"file": ("expense-v1.zip", _claude_plugin_zip(version="1.0.0"), "application/zip")},
            )
            assert r_clash.status_code == 409

            # Analyst CANNOT approve Tier B
            r_deny = await client.post(
                "/v1/plugins/expense-reports/approve",
                headers=analyst_hdr,
            )
            assert r_deny.status_code == 403

            # Admin approves Tier B -> active + commands exposed
            r_ok = await client.post(
                "/v1/plugins/expense-reports/approve",
                headers=admin_hdr,
            )
            assert r_ok.status_code == 200
            assert r_ok.json()["status"] == "active"

            cmds = await client.get("/v1/skills/commands", headers=analyst_hdr)
            assert cmds.status_code == 200
            assert cmds.json()[0]["command_id"] == "/expense-reports:audit"

            # Upgrade to v2 stages pending_upgrade WITHOUT taking v1 offline
            r_v2 = await client.post(
                "/v1/plugins/install",
                headers=admin_hdr,
                files={"file": ("expense-v2.zip", _claude_plugin_zip(version="2.0.0"), "application/zip")},
            )
            assert r_v2.status_code == 201
            assert r_v2.json()["plugin"]["status"] == "active"
            assert r_v2.json()["plugin"]["active_sha256"] == sha_v1
            assert "pending_upgrade" in r_v2.json()["plugin"]["manifest"]["raw_manifest"]
            sha_v2 = r_v2.json()["plugin"]["manifest"]["raw_manifest"]["pending_upgrade"]["bundle_sha256"]
            assert sha_v2 != sha_v1

            # Diff endpoint surfaces pending upgrade + SkillVersion history
            r_diff = await client.get("/v1/plugins/installed/expense-reports/diff", headers=admin_hdr)
            assert r_diff.status_code == 200
            assert "pending_upgrade:2.0.0" in r_diff.json()["trigger"]

            # Approve promotes v2 atomically
            r_prom = await client.post("/v1/plugins/expense-reports/approve", headers=admin_hdr)
            assert r_prom.status_code == 200
            assert r_prom.json()["active_sha256"] == sha_v2
            assert r_prom.json()["active_version"] == "2.0.0"
            assert "pending_upgrade" not in r_prom.json()["manifest"]["raw_manifest"]

            # Roll back to v1
            r_rb = await client.post(
                "/v1/plugins/expense-reports/rollback",
                headers=admin_hdr,
                json={"bundle_sha256": sha_v1},
            )
            assert r_rb.status_code == 200
            assert r_rb.json()["active_sha256"] == sha_v1
            assert r_rb.json()["active_version"] == "1.0.0"

            # Unified skills catalog exposes built-in packs + installed plugins
            cat = await client.get("/v1/skills/catalog", headers=analyst_hdr)
            assert cat.status_code == 200
            assert len(cat.json()["builtin_skills"]) >= 4
            assert any(p["plugin_id"] == "expense-reports" for p in cat.json()["installed_plugins"])

            # Internal bundle streaming works for authorized project JWT, fails for wrong project
            tok_ok = sign_principal_token(
                AuthPrincipal(subject="alice", role="analyst"),
                settings,
                project_id="prj_default",
            )
            tok_other = sign_principal_token(
                AuthPrincipal(subject="bob", role="analyst"),
                settings,
                project_id="prj_other",
            )
            assert (
                await client.get(
                    f"/internal/v1/plugins/expense-reports/bundles/{sha_v1}",
                    headers={PRINCIPAL_HEADER: f"Bearer {tok_other}"},
                )
            ).status_code == 404
            r_bundle = await client.get(
                f"/internal/v1/plugins/expense-reports/bundles/{sha_v1}",
                headers={PRINCIPAL_HEADER: f"Bearer {tok_ok}"},
            )
            assert r_bundle.status_code == 200
            assert r_bundle.headers["X-Vernier-Bundle-SHA256"] == sha_v1
            assert len(r_bundle.content) > 50

            # Delete lifecycle (analyst denied, admin succeeds)
            assert (
                await client.delete("/v1/plugins/installed/expense-reports", headers=analyst_hdr)
            ).status_code == 403
            assert (
                await client.delete("/v1/plugins/installed/expense-reports", headers=admin_hdr)
            ).status_code == 204
            assert (
                await client.get("/v1/plugins/installed/expense-reports", headers=admin_hdr)
            ).status_code == 404

            # Audit log recorded lifecycle actions
            audit_rows = [
                e for e in await svc.store.list_audit_events() if e.target_id == "expense-reports"
            ]
            actions = {e.action for e in audit_rows}
            assert {
                "plugin.installed",
                "plugin.approved",
                "plugin.rolled_back",
                "plugin.deleted",
            } <= actions
    finally:
        await svc.close()

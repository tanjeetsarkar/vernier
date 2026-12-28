"""Phase 4 tests: `vernier_sandbox` isolation, secret scrubbing, truncation, timeouts, hash check."""

from __future__ import annotations

import base64
import hashlib
import io
import subprocess
import sys
import zipfile
from pathlib import Path

import httpx

from omni_bi.plugins.bundle_importer import parse_plugin_bundle
from vernier_contracts.sandbox import SandboxExecRequest, SandboxInlineFile
from vernier_sandbox.server import create_sandbox_app


def _script_bundle(script_body: str, *, name: str = "sbx-demo") -> tuple[bytes, str]:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            ".claude-plugin/plugin.json",
            f'{{"name":"{name}","version":"1.0.0","description":"Sandbox test"}}',
        )
        zf.writestr(
            "skills/run/SKILL.md",
            "---\nname: run\ndescription: test\n---\nRun ${CLAUDE_SKILL_DIR}/scripts/run.py",
        )
        info = zipfile.ZipInfo("skills/run/scripts/run.py")
        info.external_attr = 0o100755 << 16
        zf.writestr(info, script_body.encode())
    parsed = parse_plugin_bundle(buf.getvalue(), source_type="zip")
    return parsed.tarball_bytes, parsed.bundle_sha256


def test_vernier_sandbox_has_zero_core_or_driver_imports() -> None:
    code = (
        "import sys; "
        "import vernier_sandbox, vernier_sandbox.executor, vernier_sandbox.server; "
        "banned = [m for m in ('omni_bi','vernier_harness','asyncpg','redis','boto3','duckdb','openai') if m in sys.modules]; "
        "assert not banned, f'unexpected imports: {banned}'"
    )
    res = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
    assert res.returncode == 0, res.stderr


async def test_sandbox_bundle_staging_secret_filter_truncation_and_timeout(
    tmp_path: Path, monkeypatch
) -> None:
    # Even if parent process somehow held secrets, child script must see NONE of them.
    monkeypatch.setenv("OMNI_BI_MASTER_KEY", "SUPER_SECRET_MASTER_KEY")
    monkeypatch.setenv("INTERNAL_JWT_SECRET", "SUPER_SECRET_JWT")
    monkeypatch.setenv("S3_SECRET_KEY", "SUPER_SECRET_S3")
    monkeypatch.setenv("OMNI_DATABASE_URL", "postgresql://secret@pg/db")

    app = create_sandbox_app(
        plugins_dir=tmp_path / "plugins",
        workspace_dir=tmp_path / "workspace",
        max_slots=2,
        max_memory_mb=0,
    )
    probe_script = (
        "import json, os, pathlib\n"
        "ws = pathlib.Path(os.environ['WORKSPACE_DIR'])\n"
        "data = (ws / 'in.txt').read_text()\n"
        "(ws / 'out' / 'result.txt').write_text(data.upper())\n"
        "print(json.dumps({'keys': sorted(os.environ.keys()), 'data': data}))\n"
    )
    tar_bytes, sha = _script_bundle(probe_script)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://vernier-sandbox:8090"
    ) as client:
        assert (await client.head(f"/bundles/sbx-demo/{sha}")).status_code == 404

        # Tampered SHA-256 rejected
        bad_sha = "0" * 64
        assert (
            await client.put(
                f"/bundles/sbx-demo/{bad_sha}",
                content=tar_bytes,
                headers={"Content-Type": "application/gzip"},
            )
        ).status_code == 400

        # Valid bundle upload succeeds
        up = await client.put(
            f"/bundles/sbx-demo/{sha}",
            content=tar_bytes,
            headers={"Content-Type": "application/gzip"},
        )
        assert up.status_code == 200
        assert (await client.head(f"/bundles/sbx-demo/{sha}")).status_code == 200

        # Execute with secret-named env_allowlist entries -> must be dropped!
        req = SandboxExecRequest(
            run_id="run_sbx_1",
            plugin_id="sbx-demo",
            bundle_sha256=sha,
            command=["python3", "${CLAUDE_SKILL_DIR}/scripts/run.py"],
            skill_rel_dir="skills/run",
            inline_files=[
                SandboxInlineFile(
                    path="in.txt",
                    content_b64=base64.b64encode(b"hello sandbox").decode("ascii"),
                )
            ],
            env_allowlist={
                "SAFE_MODE": "yes",
                "AWS_SECRET_ACCESS_KEY": "nope",
                "API_KEY": "nope",
                "LLM_TOKEN": "nope",
            },
            return_output_files=True,
        )
        res = await client.post("/exec", json=req.model_dump(mode="json"))
        assert res.status_code == 200, res.text
        body = res.json()
        assert body["exit_code"] == 0, body["stderr"]
        import json

        parsed = json.loads(body["stdout"])
        assert parsed["data"] == "hello sandbox"
        assert "SAFE_MODE" in parsed["keys"]
        for leaked in (
            "OMNI_BI_MASTER_KEY",
            "INTERNAL_JWT_SECRET",
            "S3_SECRET_KEY",
            "OMNI_DATABASE_URL",
            "AWS_SECRET_ACCESS_KEY",
            "API_KEY",
            "LLM_TOKEN",
        ):
            assert leaked not in parsed["keys"]
        assert len(body["output_files"]) == 1
        out_bytes = base64.b64decode(body["output_files"][0]["content_b64"])
        assert out_bytes == b"HELLO SANDBOX"
        assert body["output_files"][0]["sha256"] == hashlib.sha256(out_bytes).hexdigest()

        # Truncation cap enforced
        loud = await client.post(
            "/exec",
            json=SandboxExecRequest(
                run_id="run_sbx_2",
                plugin_id="sbx-demo",
                bundle_sha256=sha,
                command=["python3", "-c", "print('A' * 5000)"],
                max_output_bytes=1024,
            ).model_dump(mode="json"),
        )
        assert loud.status_code == 200
        assert loud.json()["truncated"] is True
        assert len(loud.json()["stdout"]) <= 1024

        # Timeout kills child process cleanly
        slow = await client.post(
            "/exec",
            json=SandboxExecRequest(
                run_id="run_sbx_3",
                plugin_id="sbx-demo",
                bundle_sha256=sha,
                command=["python3", "-c", "import time; time.sleep(30)"],
                timeout_seconds=1,
            ).model_dump(mode="json"),
        )
        assert slow.status_code == 200
        assert slow.json()["exit_code"] == -9
        assert "timed out" in slow.json()["stderr"]


def test_sandbox_workspace_boundary_and_alias_path_jail(tmp_path: Path) -> None:
    import pytest

    from vernier_harness.sandbox_client import build_alias_command
    from vernier_sandbox.executor import _prepare_slot, resolve_command

    plugin_root = tmp_path / "plugins" / "demo" / ("a" * 64)
    plugin_root.mkdir(parents=True)
    ws = tmp_path / "ws"
    ws.mkdir()

    # Exact `/workspace` boundary replacement must NOT corrupt `/workspace-extra`
    expanded = resolve_command(
        ["python3", "/workspace/run.py", "/workspace-extra/keep.txt"],
        plugin_root=plugin_root,
        skill_dir=plugin_root,
        workspace=ws / "slot_1",
    )
    assert expanded[1] == f"{ws / 'slot_1'}/run.py"
    assert expanded[2] == "/workspace-extra/keep.txt"

    # Slot dir created with 0o700
    slot_dir, _, _ = _prepare_slot(
        SandboxExecRequest(
            run_id="r1", plugin_id="demo", bundle_sha256="a" * 64, command=["true"]
        ),
        plugin_root=plugin_root,
        workspace_base=ws,
        plugins_dir=tmp_path / "plugins",
    )
    try:
        assert (slot_dir.stat().st_mode & 0o777) == 0o700
    finally:
        import shutil

        shutil.rmtree(slot_dir, ignore_errors=True)

    # Path-jailed aliases reject escapes outside `/workspace` or `plugin_root`
    p_root = "/plugins/demo/" + ("a" * 64)
    assert build_alias_command("Read", {"path": "notes.txt"}, plugin_root=p_root) == [
        "cat",
        "--",
        "/workspace/notes.txt",
    ]
    assert build_alias_command(
        "Read", {"path": f"{p_root}/SKILL.md"}, plugin_root=p_root
    ) == ["cat", "--", f"{p_root}/SKILL.md"]
    with pytest.raises(ValueError, match=r"sandbox jail|traversal"):
        build_alias_command("Read", {"path": "/etc/passwd"}, plugin_root=p_root)
    with pytest.raises(ValueError, match="forbidden"):
        build_alias_command(
            "Write", {"path": "${CLAUDE_PLUGIN_ROOT}/SKILL.md", "content": "x"}, plugin_root=p_root
        )
    with pytest.raises(ValueError, match="traversal"):
        build_alias_command("Grep", {"pattern": "x", "path": "../../etc"}, plugin_root=p_root)


def test_sandbox_startup_disk_scan_and_refcounted_lru(tmp_path: Path) -> None:
    from vernier_sandbox.server import SandboxState

    plugins_dir = tmp_path / "plugins"
    ws_dir = tmp_path / "ws"
    sha_a = "a" * 64
    sha_b = "b" * 64
    (plugins_dir / "alpha" / sha_a).mkdir(parents=True)
    (plugins_dir / "alpha" / sha_a / "x.txt").write_bytes(b"1" * 100)
    (plugins_dir / "beta" / sha_b).mkdir(parents=True)
    (plugins_dir / "beta" / sha_b / "y.txt").write_bytes(b"2" * 100)

    state = SandboxState(plugins_dir=plugins_dir, workspace_dir=ws_dir, max_cache_mb=32)
    assert state.is_cached("alpha", sha_a)
    assert state.is_cached("beta", sha_b)

    # Mark alpha in-use; forcing tiny cache limit must skip alpha and evict beta
    state.max_cache_bytes = 50
    state._in_use[("alpha", sha_a)] = 1
    state._evict_if_needed()
    assert (plugins_dir / "alpha" / sha_a).is_dir()
    assert not (plugins_dir / "beta" / sha_b).is_dir()

"""Unit tests for v1.2 M13.2 `omni-bi init` and `omni-bi doctor` CLI commands."""

from __future__ import annotations

import json
import os
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr
from typer.testing import CliRunner

from omni_bi.cli import app, run_doctor_checks
from omni_bi.config import Settings
from omni_bi.config_loader import load_modular_config
from omni_bi.security.auth import verify_password
from omni_bi.security.secrets import SecretsCipher, generate_master_key
from omni_bi.store.sqlite_store import SQLiteStore
from tests.conftest import TEST_DIM

runner = CliRunner()


def _parse_env(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            out[k] = v
    return out


def test_init_creates_minimal_env_and_configs_and_guards_overwrite(tmp_path: Path) -> None:
    target = tmp_path / "ws"
    res = runner.invoke(
        app,
        [
            "init",
            "--dir",
            str(target),
            "--non-interactive",
            "--auth-mode",
            "local",
            "--admin-password",
            "super-secret-pw",
            "--llm-base-url",
            "http://localhost:11434/v1",
            "--llm-api-key",
            "ollama",
            "--llm-model",
            "qwen2.5:7b",
            "--web-search",
            "searxng",
        ],
    )
    assert res.exit_code == 0, res.output

    env_path = target / ".env"
    env = _parse_env(env_path)
    assert env["OMNI_AUTH_MODE"] == "local"
    assert env["LLM_MODEL"] == "qwen2.5:7b"
    assert env["WEB_SEARCH_PROVIDER"] == "searxng"
    assert SecretsCipher(env["OMNI_BI_MASTER_KEY"]).configured
    assert verify_password("super-secret-pw", env["OMNI_ADMIN_PASSWORD_HASH"])
    assert len(env["OMNI_SESSION_SECRET"]) >= 20
    if os.name == "posix":
        assert stat.S_IMODE(env_path.stat().st_mode) == 0o600

    cfg = load_modular_config(target / "config")
    assert cfg.runtime.server.auth_required is True
    assert cfg.llm.models.primary == "qwen2.5:7b"
    assert "planner" in cfg.prompts

    # Refuses to overwrite without --force.
    blocked = runner.invoke(
        app,
        ["init", "--dir", str(target), "--non-interactive", "--admin-password", "other"],
    )
    assert blocked.exit_code == 1
    assert "refusing to overwrite" in blocked.output

    # Overwrites cleanly with --force.
    forced = runner.invoke(
        app,
        [
            "init",
            "--dir",
            str(target),
            "--non-interactive",
            "--admin-password",
            "new-secret-pw",
            "--force",
        ],
    )
    assert forced.exit_code == 0, forced.output
    assert verify_password("new-secret-pw", _parse_env(env_path)["OMNI_ADMIN_PASSWORD_HASH"])


async def test_doctor_checks_all_pass_when_healthy(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir()
    (cfg_dir / "runtime.yaml").write_text("sql:\n  row_limit: 500\n", encoding="utf-8")
    env_file = tmp_path / ".env"
    env_file.write_text(
        f"OMNI_AUTH_MODE=local\nOMNI_BI_MASTER_KEY={generate_master_key()}\n",
        encoding="utf-8",
    )
    if os.name == "posix":
        os.chmod(env_file, 0o600)

    settings = Settings(
        _env_file=env_file,  # pyright: ignore[reportCallIssue]
        omni_data_dir=data_dir,
        store_backend="sqlite",
        blob_backend="local",
        bus_backend="memory",
        llm_provider="openai",
        llm_base_url="http://llm.local/v1",
        web_search_provider="searxng",
        web_search_url="http://searx.local",
        docling_url="http://docling.local",
        omni_readyz_require_worker=True,
    )
    store = SQLiteStore(settings.sqlite_path, embedding_dim=TEST_DIM)
    await store.set_worker_heartbeat(datetime.now(UTC))
    await store.close()

    transport = httpx.MockTransport(lambda req: httpx.Response(200, json={"ok": True}))
    checks = run_doctor_checks(
        settings, config_dir=cfg_dir, env_file=env_file, transport=transport
    )
    assert len(checks) == 8
    assert all(c.status == "pass" for c in checks), checks


async def test_doctor_detects_failures_and_security_warnings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bad_cfg = tmp_path / "bad_cfg"
    bad_cfg.mkdir()
    (bad_cfg / "llm.yaml").write_text("bad_key: 1\n", encoding="utf-8")

    env_file = tmp_path / ".env"
    env_file.write_text("SQL_ROW_LIMIT=100\n", encoding="utf-8")

    settings = Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        omni_data_dir=tmp_path / "data",
        store_backend="sqlite",
        blob_backend="local",
        bus_backend="memory",
        omni_host="0.0.0.0",
        omni_auth_required=False,
        omni_bi_master_key=SecretStr("not-a-valid-fernet-key"),
        omni_readyz_require_worker=True,
        llm_provider="openai",
        llm_base_url="http://llm.down/v1",
    )
    store = SQLiteStore(settings.sqlite_path, embedding_dim=TEST_DIM)
    await store.set_worker_heartbeat(datetime.now(UTC) - timedelta(hours=2))
    await store.close()

    def failing_transport(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=req)

    checks = run_doctor_checks(
        settings,
        config_dir=bad_cfg,
        env_file=env_file,
        transport=httpx.MockTransport(failing_transport),
    )
    by_name = {c.name: c for c in checks}
    assert by_name["config_schema"].status == "fail"
    assert by_name["fernet_key"].status == "fail"
    assert by_name["worker_heartbeat"].status == "fail"
    assert by_name["llm_reachability"].status == "warn"
    assert by_name["security_posture"].status == "warn"
    assert "non-loopback" in by_name["security_posture"].message

    # CLI --json mode exits 1 on failures and returns valid JSON array.
    monkeypatch.setenv("OMNI_CONFIG_DIR", str(bad_cfg))
    monkeypatch.setenv("OMNI_BI_MASTER_KEY", "bad-key")
    cli_res = runner.invoke(
        app,
        ["doctor", "--config-dir", str(bad_cfg), "--env-file", str(env_file), "--json"],
    )
    assert cli_res.exit_code == 1
    payload = json.loads(cli_res.output)
    assert len(payload) == 8
    assert any(item["status"] == "fail" for item in payload)

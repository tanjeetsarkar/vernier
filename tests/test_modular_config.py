"""Unit tests for v1.2 M13.1 modular YAML config loader and Settings precedence."""

from __future__ import annotations

from pathlib import Path

import pytest

from omni_bi.config import Settings
from omni_bi.config_loader import (
    find_legacy_env_keys,
    load_modular_config,
    load_prompt,
)


def test_missing_config_dir_returns_defaults(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OMNI_CONFIG_DIR", str(tmp_path / "does_not_exist"))
    cfg = load_modular_config()
    assert cfg.loaded_files == []
    assert cfg.runtime.server.auth_required is False
    assert cfg.runtime.sql.row_limit == 500
    assert cfg.llm.models.primary == "qwen2.5:3b"
    assert cfg.agents.research.max_facets == 5
    assert cfg.access.extensions.allow_analyst_mcp_servers is False


def test_repo_starter_config_files_validate_cleanly() -> None:
    cfg = load_modular_config(Path("config"))
    assert len(cfg.loaded_files) == 5
    assert "planner" in cfg.prompts
    assert cfg.prompts["planner"].version == "1.0"
    assert cfg.runtime.egress.allow_private_hosts is False
    assert cfg.access.extensions.allow_analyst_mcp_servers is False


def test_five_var_bootstrap_env_boots_cleanly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OMNI_CONFIG_DIR", str(tmp_path / "empty_config"))
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            [
                "OMNI_AUTH_MODE=oidc",
                "OMNI_BI_MASTER_KEY=test-master-key",
                "LLM_BASE_URL=http://localhost:11434/v1",
                "LLM_API_KEY=ollama",
                "LLM_MODEL=qwen2.5:7b",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    settings = Settings(_env_file=env_file)  # pyright: ignore[reportCallIssue]
    assert settings.omni_bi_auth_mode == "oidc"
    assert settings.llm_model == "qwen2.5:7b"
    assert settings.sql_row_limit == 500
    assert settings.web_search_allow_private_hosts is False
    assert settings.workflow_allow_private_hosts is False
    assert find_legacy_env_keys(env_file) == []


def test_precedence_init_over_env_over_dotenv_over_yaml_over_defaults(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir()
    (cfg_dir / "runtime.yaml").write_text(
        "server:\n"
        "  auth_required: true\n"
        "  upload_max_mb: 50\n"
        "sql:\n"
        "  row_limit: 250\n"
        "  timeout_seconds: 7\n"
        "egress:\n"
        "  allow_private_hosts: true\n",
        encoding="utf-8",
    )
    (cfg_dir / "llm.yaml").write_text(
        'models:\n  primary: "yaml-model"\n  fast: "yaml-fast"\n',
        encoding="utf-8",
    )
    (cfg_dir / "access.yaml").write_text(
        "roles:\n  oidc_group_map:\n    admin: [ops-admins, sec-admins]\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("OMNI_CONFIG_DIR", str(cfg_dir))

    env_file = tmp_path / ".env"
    env_file.write_text(
        "LLM_MODEL=dotenv-model\nSQL_ROW_LIMIT=123\nOMNI_BI_AUTH_MODE=forward_auth\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("LLM_TIMEOUT_SECONDS", "99")

    s = Settings(_env_file=env_file, sql_timeout_seconds=12.5)  # pyright: ignore[reportCallIssue]
    # init kwarg beats YAML
    assert s.sql_timeout_seconds == 12.5
    # process env beats YAML
    assert s.llm_timeout_seconds == 99.0
    # .env beats YAML
    assert s.llm_model == "dotenv-model"
    assert s.sql_row_limit == 123
    # OMNI_BI_AUTH_MODE alias still works
    assert s.omni_bi_auth_mode == "forward_auth"
    # YAML beats defaults; egress.allow_private_hosts maps ONLY to web_search_allow_private_hosts
    assert s.omni_auth_required is True
    assert s.upload_max_bytes == 50_000_000
    assert s.web_search_allow_private_hosts is True
    assert s.workflow_allow_private_hosts is False
    assert s.omni_oidc_admin_groups == "ops-admins,sec-admins"
    assert s.modular.llm.models.fast == "yaml-fast"

    # Process env beats .env too
    monkeypatch.setenv("LLM_MODEL", "proc-env-model")
    s2 = Settings(_env_file=env_file)  # pyright: ignore[reportCallIssue]
    assert s2.llm_model == "proc-env-model"


def test_invalid_yaml_and_legacy_env_detection(tmp_path: Path) -> None:
    bad_dir = tmp_path / "bad_cfg"
    bad_dir.mkdir()
    (bad_dir / "runtime.yaml").write_text("unknown_key: true\n", encoding="utf-8")
    with pytest.raises(ValueError, match="invalid config"):
        load_modular_config(bad_dir)

    prompts_dir = tmp_path / "ok_cfg" / "prompts"
    prompts_dir.mkdir(parents=True)
    (prompts_dir / "planner.yaml").write_text(
        'version: "1.2"\ndescription: "test"\ntemplate: "Hello"\n',
        encoding="utf-8",
    )
    tpl = load_prompt("planner", tmp_path / "ok_cfg")
    assert tpl is not None and tpl.version == "1.2" and tpl.template == "Hello"

    env_file = tmp_path / "legacy.env"
    env_file.write_text(
        "OMNI_AUTH_MODE=local\nOMNI_BI_AUTH_MODE=local\nSQL_ROW_LIMIT=100\n# comment\nFETCH_TIMEOUT_SECONDS=20\n",
        encoding="utf-8",
    )
    assert find_legacy_env_keys(env_file) == ["SQL_ROW_LIMIT", "FETCH_TIMEOUT_SECONDS"]


def test_yaml_limits_are_rejected(tmp_path: Path) -> None:
    cfg_dir = tmp_path / "limits_cfg"
    cfg_dir.mkdir()
    (cfg_dir / "agents.yaml").write_text("research:\n  max_steps: 12\n", encoding="utf-8")
    with pytest.raises(ValueError, match="invalid config"):
        load_modular_config(cfg_dir)

    (cfg_dir / "agents.yaml").unlink()
    (cfg_dir / "llm.yaml").write_text(
        "budgets:\n  default_project_monthly_tokens: 1000\n", encoding="utf-8"
    )
    with pytest.raises(ValueError, match="invalid config"):
        load_modular_config(cfg_dir)

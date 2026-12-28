"""Tests ensuring `research.max_tool_calls` flows from `agents.yaml` into Core and Harness."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import cast

from omni_bi.config_loader import load_modular_config
from omni_bi.harness.runner import RunManager
from omni_bi.services import Services
from vernier_harness.config import HarnessSettings


def test_max_tool_calls_loaded_from_agents_yaml(tmp_path: Path) -> None:
    agents_yaml = tmp_path / "agents.yaml"
    agents_yaml.write_text(
        "research:\n"
        "  max_steps: 20\n"
        "  max_tool_calls: 42\n",
        encoding="utf-8",
    )

    modular = load_modular_config(tmp_path)
    assert modular.agents.research.max_tool_calls == 42

    harness_limits = HarnessSettings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        omni_config_dir=tmp_path,
    ).load_agents_yaml()
    assert harness_limits.max_tool_calls == 42

    fake_services = cast(
        Services,
        SimpleNamespace(
            store=SimpleNamespace(),
            bus=SimpleNamespace(),
            registry=SimpleNamespace(),
            settings=SimpleNamespace(
                modular=modular,
                default_timeout_seconds=180,
                harness_mode="remote",
            ),
        ),
    )
    budget = RunManager(fake_services)._run_budget()
    assert budget.max_steps == 20
    assert budget.max_tool_calls == 42
    assert budget.max_tokens == 500_000

    clamped = RunManager(fake_services)._run_budget(remaining_monthly_tokens=75_000)
    assert clamped.max_tokens == 75_000


def test_max_tokens_configured_in_agents_yaml_not_clamped_to_120k(tmp_path: Path) -> None:
    (tmp_path / "agents.yaml").write_text(
        "research:\n  max_steps: 20\n  max_tokens: 750000\n", encoding="utf-8"
    )
    modular = load_modular_config(tmp_path)
    assert modular.agents.research.max_tokens == 750_000
    assert (
        HarnessSettings(_env_file=None, omni_config_dir=tmp_path)  # pyright: ignore[reportCallIssue]
        .load_agents_yaml()
        .max_tokens
        == 750_000
    )


def test_max_tool_calls_defaults_to_24_when_omitted(tmp_path: Path) -> None:
    (tmp_path / "agents.yaml").write_text("research:\n  max_steps: 12\n", encoding="utf-8")
    assert load_modular_config(tmp_path).agents.research.max_tool_calls == 24
    assert (
        HarnessSettings(
            _env_file=None,  # pyright: ignore[reportCallIssue]
            omni_config_dir=tmp_path,
        )
        .load_agents_yaml()
        .max_tool_calls
        == 24
    )

"""Tests ensuring operational limits come strictly from DB `runtime_settings` (never YAML)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import cast

from omni_bi.harness.runner import RunManager
from omni_bi.runtime_settings import RuntimeConfigCache
from omni_bi.services import Services
from vernier_contracts.settings_v2 import RuntimeLimitsConfig
from vernier_harness.config import HarnessSettings, merge_runtime_limits


def test_harness_ignores_legacy_yaml_limits(tmp_path: Path) -> None:
    agents_yaml = tmp_path / "agents.yaml"
    agents_yaml.write_text(
        "research:\n"
        "  max_steps: 99\n"
        "  max_tool_calls: 199\n"
        "  max_tokens: 999999\n"
        "  mandatory_visual_fallback: false\n"
        "approvals:\n"
        "  require_hitl_for_actions: false\n",
        encoding="utf-8",
    )

    policy = HarnessSettings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        omni_config_dir=tmp_path,
    ).load_agents_policy()
    defaults = RuntimeLimitsConfig()
    assert policy.max_steps == defaults.max_steps
    assert policy.max_tool_calls == defaults.max_tool_calls
    assert policy.max_tokens == defaults.max_tokens_per_run
    assert policy.mandatory_visual_fallback is False
    assert policy.require_hitl_for_actions is False
    assert policy.override_keys == frozenset()


def test_runtime_config_cache_flows_into_run_manager_and_harness(tmp_path: Path) -> None:
    cfg = RuntimeLimitsConfig(
        max_steps=18,
        max_tool_calls=55,
        max_tokens_per_run=300_000,
        wall_clock_seconds=420,
        llm_timeout_seconds=75,
        sandbox_timeout_seconds=45,
    )
    cache = RuntimeConfigCache(cfg)
    fake_services = cast(
        Services,
        SimpleNamespace(
            store=SimpleNamespace(),
            bus=SimpleNamespace(),
            registry=SimpleNamespace(),
            runtime_config=cache,
            settings=SimpleNamespace(harness_mode="remote"),
        ),
    )
    budget = RunManager(fake_services)._run_budget()
    assert budget.max_steps == 18
    assert budget.max_tool_calls == 55
    assert budget.max_tokens == 300_000
    assert budget.default_timeout_seconds == 420

    clamped = RunManager(fake_services)._run_budget(remaining_monthly_tokens=75_000)
    assert clamped.max_tokens == 75_000

    base = HarnessSettings(_env_file=None, omni_config_dir=tmp_path).load_agents_policy()  # pyright: ignore[reportCallIssue]
    merged = merge_runtime_limits(base, cfg.model_dump())
    assert merged.max_steps == 18
    assert merged.max_tool_calls == 55
    assert merged.max_tokens == 300_000
    assert merged.default_timeout_seconds == 420
    assert merged.llm_timeout_seconds == 75.0
    assert merged.sandbox_timeout_seconds == 45.0
    assert {"max_steps", "max_tool_calls", "llm_timeout_seconds", "sandbox_timeout_seconds"} <= merged.override_keys

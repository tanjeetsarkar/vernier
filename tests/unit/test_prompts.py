"""M6: stability-ordered prompt assembly (byte-identical prefix, 4 KB semantic cap, history)."""

from __future__ import annotations

from datetime import timedelta

from omni_bi.harness.prompts import (
    PLAN_HEADER,
    SEMANTIC_BUDGET_BYTES,
    SYSTEM_PROMPT,
    build_system_prompt,
    opening_messages,
    semantic_block,
)
from omni_bi.models import ColumnProfile, Dataset, Run, SemanticEntry, new_id, utcnow
from omni_bi.store.sqlite_store import SQLiteStore


def _entry(name: str, **kw: object) -> SemanticEntry:
    now = utcnow()
    base: dict[str, object] = {
        "id": new_id("sem"),
        "kind": "metric",
        "name": name,
        "description": f"Definition of {name}",
        "sql_expression": "SUM(revenue)",
        "created_at": now,
        "updated_at": now,
    }
    return SemanticEntry.model_validate(base | kw)


def _dataset(name: str) -> Dataset:
    return Dataset(
        id=new_id("ds"),
        name=name,
        source_plugin="local_dataset",
        source_uri=f"file:///{name}.csv",
        blob_hash="h",
        row_count=10,
        columns=[ColumnProfile(name="revenue", dtype="DOUBLE", null_pct=0, distinct_count=10)],
        ingested_at=utcnow(),
    )


def test_order_is_static_then_semantic_then_profiles_sorted() -> None:
    system = build_system_prompt(
        [_entry("zeta"), _entry("alpha"), _entry("hidden", endorsed=False)],
        [_dataset("orders"), _dataset("accounts")],
    )
    assert system.startswith(SYSTEM_PROMPT)
    start = len(SYSTEM_PROMPT)
    sem = system.index("ENDORSED SEMANTIC LAYER (", start)
    prof = system.index("DATASET PROFILES (", start)
    assert start <= sem < prof
    assert system.index("- alpha") < system.index("- zeta") < prof
    assert "hidden" not in system
    assert system.index("- accounts") < system.index("- orders")


def test_prefix_is_byte_identical_regardless_of_input_order() -> None:
    entries, datasets = [_entry("b"), _entry("a")], [_dataset("y"), _dataset("x")]
    first = build_system_prompt(entries, datasets)
    again = build_system_prompt(list(reversed(entries)), list(reversed(datasets)))
    assert first.encode() == again.encode()


def test_semantic_block_is_capped_and_points_to_lookup() -> None:
    entries = [_entry(f"metric_{i:03d}", description="x" * 300) for i in range(60)]
    block = semantic_block(entries)
    assert len(block.encode()) <= SEMANTIC_BUDGET_BYTES
    assert "call lookup_semantic" in block and "- metric_000" in block
    long_sql = semantic_block([_entry("big", sql_expression="SELECT " + "a, " * 2000 + "b")])
    assert "full text via lookup_semantic" in long_sql


async def test_consecutive_turns_share_prefix_and_include_history(store: SQLiteStore) -> None:
    thread = await store.create_thread("t")
    await store.add_semantic_entry(_entry("net_revenue"))
    now = utcnow()
    first = Run(
        id=new_id("run"),
        thread_id=thread.id,
        prompt="Q1?",
        created_at=now,
        updated_at=now,
    )
    await store.create_run(first)
    turn1 = await opening_messages(store, first, '{"plan": 1}')
    await store.update_run(first.id, status="completed", final_answer="Answer one")

    later = now + timedelta(seconds=1)
    second = Run(
        id=new_id("run"), thread_id=thread.id, prompt="Q2?", created_at=later, updated_at=later
    )
    await store.create_run(second)
    turn2 = await opening_messages(store, second, '{"plan": 2}')

    assert turn1[0]["content"].encode() == turn2[0]["content"].encode()
    assert "net_revenue" in turn2[0]["content"]
    assert [m["role"] for m in turn1] == ["system", "system", "user"]
    assert [(m["role"], m["content"]) for m in turn2[1:3]] == [
        ("user", "Q1?"),
        ("assistant", "Answer one"),
    ]
    assert turn2[3]["content"].startswith(PLAN_HEADER) and turn2[-1]["content"] == "Q2?"


def test_create_view_description_is_order_independent() -> None:
    from omni_bi.config import Settings
    from omni_bi.plugins.registry import PluginRegistry
    from omni_bi.plugins.tools.create_view import CreateViewTool
    from omni_bi.plugins.visualizers.brief_spec import BriefVisualizer
    from omni_bi.plugins.visualizers.table_spec import TableVisualizer

    settings = Settings(_env_file=None)  # pyright: ignore[reportCallIssue]
    first_reg = PluginRegistry(settings)
    first_reg.register(TableVisualizer(), "builtin", "visualizer")
    first_reg.register(BriefVisualizer(), "builtin", "visualizer")
    second_reg = PluginRegistry(settings)
    second_reg.register(BriefVisualizer(), "builtin", "visualizer")
    second_reg.register(TableVisualizer(), "builtin", "visualizer")

    tool = CreateViewTool()
    tool.bind(first_reg.visualizers)
    first = tool.description
    tool.bind(second_reg.visualizers)
    assert tool.description == first
    assert first.index("brief:") < first.index("table:")


def test_prompt_and_tool_descriptions_cover_supporting_guidance() -> None:
    from omni_bi.plugins.tools.doc_search import DocSearchTool
    from omni_bi.plugins.tools.record_decision import RecordDecisionTool
    from omni_bi.plugins.visualizers.table_spec import TableVisualizer

    prompt_text = " ".join(SYSTEM_PROMPT.split())
    assert "asks for a recommendation or decision" in prompt_text
    assert "asks for or decision" not in prompt_text
    assert "short excerpt" in DocSearchTool.description
    assert "not full documents" in DocSearchTool.description
    for level in ("`high`", "`medium`", "`low`"):
        assert level in RecordDecisionTool.description
    assert "columns length" in TableVisualizer.description


def test_get_system_prompt_reads_planner_yaml_and_falls_back(tmp_path: object) -> None:
    from pathlib import Path

    from omni_bi.harness.prompts import get_system_prompt

    assert isinstance(tmp_path, Path)
    # Missing directory falls back to built-in SYSTEM_PROMPT.
    assert get_system_prompt(tmp_path / "missing") == SYSTEM_PROMPT

    # Empty planner template falls back to built-in SYSTEM_PROMPT.
    prompts_dir = tmp_path / "prompts"
    prompts_dir.mkdir()
    (prompts_dir / "planner.yaml").write_text(
        'version: "1.1"\ndescription: "empty"\ntemplate: "   "\n',
        encoding="utf-8",
    )
    assert get_system_prompt(tmp_path) == SYSTEM_PROMPT

    # Custom template overrides both get_system_prompt() and build_system_prompt().
    (prompts_dir / "planner.yaml").write_text(
        'version: "2.0"\ndescription: "custom"\ntemplate: |\n  Custom analyst rules.\n',
        encoding="utf-8",
    )
    custom = get_system_prompt(tmp_path)
    assert custom == "Custom analyst rules.\n"
    built = build_system_prompt([], [], system_prompt=custom)
    assert built.startswith("Custom analyst rules.\n")


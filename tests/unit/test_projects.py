"""M11 migration, naming, and scoped SQL with shared physical data."""

import sqlite3
from pathlib import Path

import pytest

from omni_bi.harness.runner import RunManager
from omni_bi.models import utcnow
from omni_bi.project_models import DEFAULT_PROJECT_ID, ProjectNameDraft, ProjectPatch
from omni_bi.services import Services
from omni_bi.store.base import SqlSecurityError
from omni_bi.store.sqlite_base import DDL
from omni_bi.store.sqlite_store import SQLiteStore
from tests.conftest import FIXTURES, TEST_DIM


async def test_v02_migration_preserves_records_and_does_not_resurrect_links(tmp_path: Path) -> None:
    path = tmp_path / "legacy.db"
    now = utcnow().isoformat()
    v02_ddl = DDL.replace(
        "    status TEXT NOT NULL,\n    messages_json",
        "    status TEXT NOT NULL,\n    budget_json TEXT NOT NULL,\n    messages_json",
    )
    with sqlite3.connect(path) as conn:
        conn.executescript(v02_ddl)
        conn.executemany(
            "INSERT INTO meta VALUES (?, ?)",
            [("schema_version", "2"), ("embedding_dim", str(TEST_DIM))],
        )
        conn.execute(
            "INSERT INTO threads VALUES (?, ?, ?, ?)", ("thr_old", "Old investigation", now, now)
        )
        conn.execute(
            "INSERT INTO runs (id, thread_id, prompt, status, budget_json, final_answer,"
            " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            ("run_old", "thr_old", "Old question", "completed", "{}", "Old answer", now, now),
        )
        conn.execute(
            "INSERT INTO decisions (id, run_id, title, recommendation, rationale, confidence,"
            " created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("dec_old", "run_old", "Prior decision", "Recommend", "Evidence", "high", now),
        )
        conn.execute(
            "INSERT INTO semantic_entries (id, kind, name, description, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            ("sem_old", "glossary", "Legacy term", "Old definition", now, now),
        )
        conn.execute(
            "INSERT INTO documents (id, source_plugin, source_uri, title, content_md,"
            "content_hash, ingested_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                "doc_old",
                "rss_news",
                "https://example.org",
                "Old article",
                "Original content",
                "old",
                now,
            ),
        )
        conn.execute(
            "INSERT INTO documents_fts VALUES (?, ?, ?)",
            ("doc_old", "Old article", "Original content"),
        )
        conn.execute(
            "INSERT INTO datasets (id, name, source_plugin, source_uri, blob_hash, row_count,"
            " profile_json, ingested_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            ("ds_old", "old_data", "local_dataset", "old_data.csv", "blob", 12, "[]", now),
        )
    conn.close()

    store = SQLiteStore(path, embedding_dim=TEST_DIM)
    try:
        [default] = await store.list_projects()
        assert (
            default.id,
            default.name,
            default.source_count,
            default.run_count,
            default.decision_count,
        ) == (DEFAULT_PROJECT_ID, "Default Workspace", 2, 1, 1)
        [thread] = await store.list_threads()
        [run] = await store.list_runs(thread.id)
        [decision] = await store.list_decisions()
        [semantic] = await store.list_semantic_entries()
        assert {item.project_id for item in (thread, run, decision, semantic)} == {
            DEFAULT_PROJECT_ID
        }
        assert (run.final_answer, decision.title, semantic.description) == (
            "Old answer",
            "Prior decision",
            "Old definition",
        )
        run_cols = {r["name"] for r in store._conn.execute("PRAGMA table_info(runs)")}
        assert "budget_json" not in run_cols
        [hit] = await store.search_documents("Original")
        [dataset] = await store.list_datasets()
        assert hit.doc_id == "doc_old" and dataset.row_count == 12
        assert await store.unlink_project_source(default.id, hit.doc_id)
    finally:
        await store.close()

    reopened = SQLiteStore(path, embedding_dim=TEST_DIM)
    try:
        assert await reopened.list_documents() == []
        shared = await reopened.create_project("Shared evidence")
        assert await reopened.link_project_source(shared.id, "doc_old") == "document"
        [doc] = await reopened.list_documents(project_id=shared.id)
        assert doc.content_md == "Original content"
    finally:
        await reopened.close()


async def test_naming_refines_once_and_cannot_overwrite_a_manual_rename(services: Services) -> None:
    project = await services.store.create_project()
    thread = await services.store.create_thread("Research", project_id=project.id)
    manager = RunManager(services)
    first = await manager.start(thread.id, "Why did medical spending change?")
    await manager.wait(first.id)
    named = await services.require_project(project.id)
    assert named.name == "Medical Spending Change" and named.name_source == "auto_derived"

    for count, prompt in enumerate(
        (
            "Compare provider costs across regions",
            "Track provider costs by year",
            "Compare providers again",
        ),
        start=2,
    ):
        run = await manager.start(thread.id, prompt)
        await manager.wait(run.id)
        assert len(await services.store.list_project_renames(project.id)) == (
            1 if count == 2 else 2
        )
    [refinement, original] = await services.store.list_project_renames(project.id)
    assert len(refinement.evidence_run_ids) == 3
    assert refinement.evidence_run_ids[0] == first.id
    assert original.evidence_run_ids == [first.id]
    assert refinement.after_json["name"].startswith("Provider Costs")

    queued_name = await services.store.create_project()
    await services.store.patch_project(queued_name.id, ProjectPatch(name="My Locked Name"))
    assert not await services.store.apply_project_name(
        queued_name, ProjectNameDraft(name="Proposed Delayed Name"), refine=False, run_ids=[]
    )
    result = await services.require_project(queued_name.id)
    assert result.name_locked and result.name == "My Locked Name"
    assert await services.store.list_project_renames(queued_name.id) == []


async def test_shared_dataset_scope_is_enforced_for_sql(services: Services) -> None:
    original = await services.ingest("local_dataset", {"path": str(FIXTURES / "sample_sales.csv")})
    [dataset] = original.datasets
    default = await services.require_project(DEFAULT_PROJECT_ID)
    assert default.name == "Sample Sales Research" and default.name_source == "auto_derived"
    project = await services.store.create_project()
    analytics = services.context(project_id=project.id).analytics
    sql = "WITH q AS (SELECT * FROM sample_sales) SELECT count(*) FROM q"
    with pytest.raises(SqlSecurityError, match="linked project datasets"):
        await analytics.execute_readonly_sql(sql)
    with pytest.raises(SqlSecurityError, match="linked project datasets"):
        await analytics.execute_readonly_sql("SELECT table_name FROM information_schema.tables")

    reused = await services.ingest(
        "local_dataset", {"path": str(FIXTURES / "sample_sales.csv")}, project_id=project.id
    )
    assert reused.skipped_duplicates == 1 and reused.datasets[0].id == dataset.id
    assert (await analytics.execute_readonly_sql(sql)).rows == [[dataset.row_count]]
    assert await services.analytics.list_tables() == [dataset.name]

    await services.store.unlink_project_source(project.id, dataset.id)
    with pytest.raises(SqlSecurityError, match="linked project datasets"):
        await analytics.execute_readonly_sql(sql)
    assert (await services.context().analytics.execute_readonly_sql(sql)).rows == [
        [dataset.row_count]
    ]


async def test_enrich_name_strips_fences_and_falls_back_on_invalid_json(
    services: Services,
) -> None:
    from omni_bi.harness.llm import ChatResponse

    fallback = ProjectNameDraft(name="Fallback Project Name", goal_summary="Fallback brief")

    class FencedNamingLLM:
        model = "fake"

        def __init__(self, reply: str) -> None:
            self.reply = reply

        async def chat(self, messages: object, tools: object) -> ChatResponse:
            return ChatResponse(content=self.reply)

        async def embed(self, texts: list[str]) -> list[list[float]]:
            return [[0.0] for _ in texts]

    services.llm = FencedNamingLLM(
        "<think>pick a title</think>\n"
        '```json\n{"name": "Northeast Sales Drop Review", '
        '"goal_summary": "Investigate Q3 revenue decline.", '
        '"domain_tags": ["sales", "logistics"]}\n```'
    )
    enriched = await services._enrich_name(fallback, ["Northeast revenue drop"])
    assert enriched.name == "Northeast Sales Drop Review"
    assert enriched.domain_tags == ["sales", "logistics"]

    services.llm = FencedNamingLLM('```json\n{"name": "Too short"}\n```')
    assert await services._enrich_name(fallback, ["short"]) == fallback

    services.llm = FencedNamingLLM('{"name": "Valid Three Words", "extra": true}')
    assert await services._enrich_name(fallback, ["extra"]) == fallback

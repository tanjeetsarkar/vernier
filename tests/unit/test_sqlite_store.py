from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path

import pytest

from omni_bi.models import ApprovalRequest, Document, Run, WorkspaceSettings, new_id, utcnow
from omni_bi.store.base import Chunk
from omni_bi.store.sqlite_base import EmbeddingDimMismatchError
from omni_bi.store.sqlite_store import SQLiteStore
from tests.conftest import TEST_DIM


def make_doc(title: str, body: str) -> Document:
    return Document(
        id=new_id("doc"),
        source_plugin="test",
        source_uri=f"https://news.test/{title}",
        title=title,
        content_md=body,
        content_hash=hashlib.sha256(body.encode()).hexdigest(),
        ingested_at=utcnow(),
    )


def axis(i: int) -> list[float]:
    vec = [0.0] * TEST_DIM
    vec[i] = 1.0
    return vec


async def test_duplicate_content_is_skipped(store: SQLiteStore) -> None:
    doc = make_doc("a", "Acme strike hits deliveries")
    assert await store.add_document(doc)
    dup = doc.model_copy(update={"id": new_id("doc")})
    assert not await store.add_document(dup)
    assert await store.count_documents() == 1


async def test_lexical_search_uses_stemming(store: SQLiteStore) -> None:
    await store.add_document(make_doc("strike", "Dockworkers are striking at northeast ports"))
    await store.add_document(make_doc("weather", "Sunny skies over the west coast"))
    hits = await store.search_documents("port strikes")
    assert [h.title for h in hits] == ["strike"]
    assert hits[0].match == "lexical"


async def test_semantic_search_finds_without_keyword_overlap(store: SQLiteStore) -> None:
    car = make_doc("cars", "Automobile sales rose")
    await store.add_document(car, [Chunk(chunk_id="c1", text=car.content_md, embedding=axis(3))])
    other = make_doc("food", "Grocery prices fell")
    await store.add_document(
        other, [Chunk(chunk_id="c2", text=other.content_md, embedding=axis(9))]
    )
    hits = await store.search_documents("vehicle", embedding=axis(3))
    assert hits[0].doc_id == car.id and hits[0].match == "semantic"


async def test_hybrid_fuses_both_retrievers(store: SQLiteStore) -> None:
    doc = make_doc("acme", "Acme logistics backlog")
    await store.add_document(doc, [Chunk(chunk_id="c1", text=doc.content_md, embedding=axis(1))])
    hits = await store.search_documents("acme backlog", embedding=axis(1))
    assert hits[0].match == "both"


async def test_fts_query_text_cannot_inject_operators(store: SQLiteStore) -> None:
    await store.add_document(make_doc("x", "plain text"))
    assert await store.search_documents('NEAR( "x" OR) AND *') == []


async def test_events_have_gapless_monotonic_seq(store: SQLiteStore) -> None:
    thread = await store.create_thread("t")
    run = Run(
        id=new_id("run"), thread_id=thread.id, prompt="p", created_at=utcnow(), updated_at=utcnow()
    )
    await store.create_run(run)
    await asyncio.gather(*(store.append_event(run.id, "step_started", {"i": i}) for i in range(20)))
    events = await store.list_events(run.id)
    assert [e.seq for e in events] == list(range(1, 21))
    assert [e.seq for e in await store.list_events(run.id, after_seq=17)] == [18, 19, 20]


async def test_approval_resolves_exactly_once(store: SQLiteStore) -> None:
    thread = await store.create_thread("t")
    run = Run(
        id=new_id("run"), thread_id=thread.id, prompt="p", created_at=utcnow(), updated_at=utcnow()
    )
    await store.create_run(run)
    apr = ApprovalRequest(
        id=new_id("apr"),
        run_id=run.id,
        action_plugin="export_report",
        action_args={},
        args_digest="0" * 64,
        reason="r",
        created_at=utcnow(),
    )
    await store.create_approval(apr)
    results = await asyncio.gather(
        *(store.resolve_approval(apr.id, "approved", "") for _ in range(5))
    )
    assert results.count(True) == 1


async def test_data_survives_reopen(tmp_path: Path) -> None:
    path = tmp_path / "omni.db"
    first = SQLiteStore(path, embedding_dim=TEST_DIM)
    await first.add_document(make_doc("persist", "durable body"))
    await first.set_workspace_settings(WorkspaceSettings(web_search_enabled=True))
    await first.close()
    second = SQLiteStore(path, embedding_dim=TEST_DIM)
    assert await second.count_documents() == 1
    assert (await second.get_workspace_settings()).web_search_enabled
    await second.close()
    with pytest.raises(EmbeddingDimMismatchError):
        SQLiteStore(path, embedding_dim=TEST_DIM * 2)


async def test_interrupted_runs_are_reported(store: SQLiteStore) -> None:
    thread = await store.create_thread("t")
    run = Run(
        id=new_id("run"),
        thread_id=thread.id,
        prompt="p",
        status="running",
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    await store.create_run(run)
    assert await store.recover_interrupted_runs() == [run.id]

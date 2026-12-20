"""M6: semantic-layer persistence, duplicate names, search, and YAML round-trip."""

from __future__ import annotations

import pytest

from omni_bi.models import SemanticEntryCreate, SemanticEntryPatch
from omni_bi.semantic import (
    create_entry,
    dump_yaml,
    import_entries,
    parse_yaml,
    patch_entry,
    search_entries,
)
from omni_bi.store.base import DuplicateNameError
from omni_bi.store.sqlite_store import SQLiteStore


def _metric(name: str, **kw: object) -> SemanticEntryCreate:
    base: dict[str, object] = {
        "kind": "metric",
        "name": name,
        "description": f"{name} description",
        "dataset_name": "sample_sales",
        "sql_expression": "SUM(revenue)",
    }
    return SemanticEntryCreate.model_validate(base | kw)


async def test_crud_and_sorted_filtered_listing(store: SQLiteStore) -> None:
    b = await create_entry(store, _metric("net_revenue", synonyms=["net sales"]))
    a = await create_entry(store, _metric("active_customer", kind="glossary", endorsed=False))
    assert [e.name for e in await store.list_semantic_entries()] == [
        "active_customer",
        "net_revenue",
    ]
    assert [e.id for e in await store.list_semantic_entries(endorsed_only=True)] == [b.id]
    assert [e.id for e in await store.list_semantic_entries(kind="glossary")] == [a.id]

    got = await store.get_semantic_entry(b.id)
    assert got is not None and got == b and got.synonyms == ["net sales"]
    updated = await patch_entry(store, a.id, SemanticEntryPatch(endorsed=True, synonyms=["dau"]))
    assert updated is not None and updated.endorsed and updated.synonyms == ["dau"]
    assert updated.updated_at >= a.updated_at
    assert await store.delete_semantic_entry(a.id)
    assert not await store.delete_semantic_entry(a.id)
    assert await store.get_semantic_entry(a.id) is None


async def test_duplicate_names_are_rejected(store: SQLiteStore) -> None:
    first = await create_entry(store, _metric("net_revenue"))
    with pytest.raises(DuplicateNameError):
        await create_entry(store, _metric(" net_revenue "))
    other = await create_entry(store, _metric("gross_margin"))
    with pytest.raises(DuplicateNameError):
        await patch_entry(store, other.id, SemanticEntryPatch(name=first.name))


async def test_search_ranks_name_and_synonym_matches(store: SQLiteStore) -> None:
    await create_entry(store, _metric("net_revenue", synonyms=["net sales"]))
    await create_entry(store, _metric("gross_margin", description="Revenue minus COGS"))
    entries = await store.list_semantic_entries()
    assert [e.name for e in search_entries(entries, "net sales", 5)] == ["net_revenue"]
    assert search_entries(entries, "revenue", 5)[0].name == "net_revenue"
    assert search_entries(entries, "headcount", 5) == []


async def test_yaml_round_trip_upserts_by_name(store: SQLiteStore) -> None:
    await create_entry(store, _metric("net_revenue", synonyms=["net sales"]))
    await create_entry(
        store,
        SemanticEntryCreate(kind="glossary", name="churn", description="Customers lost"),
    )
    text = dump_yaml(await store.list_semantic_entries())
    assert text.index("churn") < text.index("net_revenue")

    fresh = SQLiteStore(":memory:", embedding_dim=64)
    try:
        assert await import_entries(fresh, parse_yaml(text)) == (2, 0)
        strip = {"id", "created_at", "updated_at"}
        assert [e.model_dump(exclude=strip) for e in await fresh.list_semantic_entries()] == [
            e.model_dump(exclude=strip) for e in await store.list_semantic_entries()
        ]
        edited = text.replace("Customers lost", "Customers lost in a month")
        assert await import_entries(fresh, parse_yaml(edited)) == (0, 2)
        churn = await fresh.get_semantic_entry_by_name("churn")
        assert churn is not None and churn.description == "Customers lost in a month"
    finally:
        await fresh.close()


def test_invalid_yaml_is_reported() -> None:
    with pytest.raises(ValueError, match="invalid semantic YAML"):
        parse_yaml("entries:\n  - kind: nonsense\n    name: x\n    description: y\n")

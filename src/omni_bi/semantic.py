"""Semantic-layer service: create/patch entries, keyword search, YAML sync, run endorsement."""

from __future__ import annotations

import json
import re
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, ValidationError

from omni_bi.models import (
    EndorseRunRequest,
    SemanticEntry,
    SemanticEntryCreate,
    SemanticEntryPatch,
    new_id,
    utcnow,
)
from omni_bi.project_models import DEFAULT_PROJECT_ID
from omni_bi.store.base import MetadataStore

YAML_VERSION = 1


class EndorseError(ValueError):
    """The run cannot be endorsed (not completed, or it executed no successful SQL)."""


class SemanticFileEntry(SemanticEntryCreate):
    """One entry in a semantic YAML file (adds provenance for endorsed queries)."""

    source_run_id: str | None = None


class SemanticFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int = YAML_VERSION
    entries: list[SemanticFileEntry]


def build_entry(
    body: SemanticEntryCreate,
    source_run_id: str | None = None,
    *,
    project_id: str = DEFAULT_PROJECT_ID,
) -> SemanticEntry:
    now = utcnow()
    fields = body.model_dump(exclude={"source_run_id"})
    fields["name"] = body.name.strip()
    return SemanticEntry(
        id=new_id("sem"),
        project_id=project_id,
        **fields,
        source_run_id=source_run_id,
        created_at=now,
        updated_at=now,
    )


async def create_entry(
    store: MetadataStore, body: SemanticEntryCreate, *, project_id: str = DEFAULT_PROJECT_ID
) -> SemanticEntry:
    entry = build_entry(body, project_id=project_id)
    await store.add_semantic_entry(entry)
    return entry


async def patch_entry(
    store: MetadataStore, entry_id: str, body: SemanticEntryPatch
) -> SemanticEntry | None:
    fields = body.model_dump(exclude_unset=True)
    if "name" in fields and fields["name"] is not None:
        fields["name"] = fields["name"].strip()
    if not fields:
        return await store.get_semantic_entry(entry_id)
    return await store.update_semantic_entry(entry_id, **fields)


def _terms(text: str) -> list[str]:
    return [t for t in re.findall(r"\w+", text.lower()) if len(t) > 1]


def search_entries(entries: list[SemanticEntry], query: str, limit: int) -> list[SemanticEntry]:
    """Rank entries by keyword overlap with name, synonyms, description, and SQL (name first)."""
    terms = set(_terms(query))
    scored: list[tuple[float, str, SemanticEntry]] = []
    for e in entries:
        name_terms = set(_terms(e.name.replace("_", " ")))
        syn_terms = {t for s in e.synonyms for t in _terms(s)}
        body_terms = set(_terms(f"{e.description} {e.sql_expression or ''}"))
        score = 3 * len(terms & name_terms) + 2 * len(terms & syn_terms) + len(terms & body_terms)
        if query.strip().lower() in (e.name.lower(), *(s.lower() for s in e.synonyms)):
            score += 10
        if score:
            scored.append((-score, e.name, e))
    return [e for *_, e in sorted(scored, key=lambda s: (s[0], s[1]))[:limit]]


# --- YAML sync ---------------------------------------------------------------------------


def dump_yaml(entries: list[SemanticEntry]) -> str:
    items = [
        SemanticFileEntry.model_validate(
            e.model_dump(exclude={"id", "project_id", "created_at", "updated_at"})
        ).model_dump(exclude_none=True)
        for e in sorted(entries, key=lambda e: e.name)
    ]
    return yaml.safe_dump(
        {"version": YAML_VERSION, "entries": items}, sort_keys=False, allow_unicode=True
    )


def parse_yaml(text: str) -> list[SemanticFileEntry]:
    try:
        raw: Any = yaml.safe_load(text) or {"entries": []}
        return SemanticFile.model_validate(raw).entries
    except (yaml.YAMLError, ValidationError) as exc:
        raise ValueError(f"invalid semantic YAML: {exc}") from exc


async def import_entries(store: MetadataStore, entries: list[SemanticFileEntry]) -> tuple[int, int]:
    """Upsert by name. Returns ``(created, updated)``."""
    created = updated = 0
    for item in entries:
        existing = await store.get_semantic_entry_by_name(item.name.strip())
        if existing is None:
            await store.add_semantic_entry(build_entry(item, item.source_run_id))
            created += 1
        else:
            fields = item.model_dump(exclude={"source_run_id"})
            fields["name"] = item.name.strip()
            await store.update_semantic_entry(existing.id, **fields)
            updated += 1
    return created, updated


# --- Endorsing a run ---------------------------------------------------------------------


def executed_sql(messages: list[dict[str, Any]]) -> list[str]:
    """SQL from `duckdb_sql` calls whose tool result was ok, in order, de-duplicated.

    Read from the persisted transcript (what actually ran), never from the model's prose.
    """
    ok_ids = set()
    for m in messages:
        if m.get("role") == "tool" and str(m.get("content", "")).startswith("{"):
            body = json.loads(m["content"])
            if body.get("tool") == "duckdb_sql" and body.get("ok"):
                ok_ids.add(m.get("tool_call_id"))
    sqls: list[str] = []
    for m in messages:
        for call in m.get("tool_calls") or []:
            fn = call.get("function", {})
            if fn.get("name") == "duckdb_sql" and call.get("id") in ok_ids:
                try:
                    sql = str(json.loads(fn.get("arguments") or "{}").get("sql", "")).strip()
                except json.JSONDecodeError:
                    continue
                if sql and sql not in sqls:
                    sqls.append(sql)
    return sqls


def slugify(text: str, max_len: int = 60) -> str:
    slug = "_".join(_terms(text))[:max_len].strip("_")
    return slug or "endorsed_query"


async def endorse_run(store: MetadataStore, run_id: str, body: EndorseRunRequest) -> SemanticEntry:
    run = await store.get_run(run_id)
    if run is None:
        raise KeyError(run_id)
    if run.status != "completed":
        raise EndorseError("only completed runs can be endorsed")
    sqls = executed_sql(await store.get_run_messages(run_id))
    if not sqls:
        raise EndorseError("run executed no successful duckdb_sql query")
    sql = ";\n\n".join(sqls)
    tables = sorted(
        d.name
        for d in await store.list_datasets(project_id=run.project_id)
        if re.search(rf"\b{re.escape(d.name)}\b", sql, re.I)
    )
    name = (
        body.name.strip()
        if body.name
        else await _free_name(store, slugify(run.prompt), run.project_id)
    )
    entry = build_entry(
        SemanticEntryCreate(
            kind="endorsed_query",
            name=name,
            description=body.description or run.prompt[:2_000],
            dataset_name=tables[0] if tables else None,
            sql_expression=sql[:8_000],
        ),
        source_run_id=run.id,
        project_id=run.project_id,
    )
    await store.add_semantic_entry(entry)
    return entry


async def _free_name(store: MetadataStore, base: str, project_id: str) -> str:
    name, n = base, 2
    while await store.get_semantic_entry_by_name(name, project_id=project_id) is not None:
        name, n = f"{base}_{n}", n + 1
    return name

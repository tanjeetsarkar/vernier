"""Execution provenance harvested from real tool results, never from the model's own claims.

The dispatcher feeds every finished tool call to `ProvenanceCollector.observe`. The collector
keeps the exact (redacted) SQL, row coverage, verbatim passages per source, data freshness and
uncertainty flags. `for_view` snapshots it onto a `ViewSpec`, `finalize` numbers the passages in
the order the answer cites them, and `raw` is persisted while a run waits for approval.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any

from pydantic import BaseModel

from omni_bi.models import CitedPassage, ExecutionProvenance, UncertaintyFlag, utcnow
from omni_bi.plugins.protocols import ToolResult
from omni_bi.project_models import DEFAULT_PROJECT_ID
from omni_bi.redact import redact_text
from omni_bi.store.base import MetadataStore

EXCERPT_CHARS = 500
MAX_QUERIES = 20
MAX_FILTERS = 10
SNIPPET_ROWS = 3
STALE_AFTER = timedelta(days=30)
_WHERE_RE = re.compile(
    r"\bWHERE\b(.+?)(?=\bGROUP\s+BY\b|\bORDER\s+BY\b|\bHAVING\b|\bLIMIT\b|\bQUALIFY\b|;|$)",
    re.IGNORECASE | re.DOTALL,
)


_HEADING_RE = re.compile(r"(^|\n)\s*#{1,6}\s+")


def _excerpt(text: str) -> str:
    return redact_text(_HEADING_RE.sub(r"\1", text), EXCERPT_CHARS)


def _rows_snippet(columns: list[str], rows: list[list[Any]]) -> str:
    lines = [" | ".join(columns)]
    lines += [" | ".join(str(v) for v in row) for row in rows[:SNIPPET_ROWS]]
    if len(rows) > SNIPPET_ROWS:
        lines.append(f"… {len(rows) - SNIPPET_ROWS} more row(s)")
    # redact_text collapses whitespace, so redact per line to keep one result row per line.
    text = "\n".join(redact_text(line, 200) for line in lines)
    return text if len(text) <= EXCERPT_CHARS else text[: EXCERPT_CHARS - 1] + "…"


class ProvenanceCollector:
    def __init__(
        self,
        store: MetadataStore,
        seed: ExecutionProvenance | None = None,
        *,
        project_id: str = DEFAULT_PROJECT_ID,
    ) -> None:
        self.store = store
        self.project_id = project_id
        self.prov = seed.model_copy(deep=True) if seed else ExecutionProvenance()
        self._passages: dict[str, CitedPassage] = {p.source_id: p for p in self.prov.passages}

    def _flag(self, flag: UncertaintyFlag) -> None:
        if flag not in self.prov.uncertainty_flags:
            self.prov.uncertainty_flags.append(flag)

    def _passage(
        self, source_id: str, title: str, uri: str, ingested_at: datetime, excerpt: str
    ) -> None:
        self.prov.data_freshness[source_id] = ingested_at
        if source_id in self._passages or not excerpt.strip():
            return
        self._passages[source_id] = CitedPassage(
            citation_index=len(self._passages) + 1,
            source_id=source_id,
            source_title=title[:200],
            source_uri=uri,
            ingested_at=ingested_at,
            excerpt=excerpt,
        )

    def record_source(
        self, source_id: str, title: str, uri: str, ingested_at: datetime, excerpt: str
    ) -> None:
        """Record provenance from Stage 2 auto-organized sources (strictly acquired data)."""
        self._passage(source_id, title, uri, ingested_at, _excerpt(excerpt))

    async def observe(self, tool: str, params: BaseModel | None, result: ToolResult) -> None:
        data: dict[str, Any] = result.data if isinstance(result.data, dict) else {}
        if tool == "duckdb_sql" and result.ok:
            await self._observe_sql(params, data)
        elif tool == "doc_search" and result.ok:
            await self._observe_search(data)
        elif tool == "web_fetch":
            await self._observe_fetch(result, data)

    async def _observe_sql(self, params: BaseModel | None, data: dict[str, Any]) -> None:
        sql = str(getattr(params, "sql", "") or "").strip()
        if sql:
            clean = redact_text(sql, EXCERPT_CHARS)
            if clean not in self.prov.sql_queries and len(self.prov.sql_queries) < MAX_QUERIES:
                self.prov.sql_queries.append(clean)
            for match in _WHERE_RE.finditer(sql):
                where = redact_text(" ".join(match.group(1).split()), 200)
                if where and where not in self.prov.filters_applied:
                    self.prov.filters_applied.append(where)
            del self.prov.filters_applied[MAX_FILTERS:]
        self.prov.rows_analyzed = (self.prov.rows_analyzed or 0) + int(data.get("row_count") or 0)
        if data.get("truncated"):
            self.prov.sampled = True
            self._flag("partial_coverage")
        snippet = _rows_snippet(list(data.get("columns") or []), list(data.get("rows") or []))
        for ref in data.get("datasets") or []:
            ds = await self.store.get_dataset(str(ref.get("id")), project_id=self.project_id)
            if ds is not None:
                self._passage(ds.id, ds.name, ds.source_uri, ds.ingested_at, snippet)

    async def _observe_search(self, data: dict[str, Any]) -> None:
        hits: list[dict[str, Any]] = list(data.get("hits") or [])
        if not hits:
            self._flag("low_confidence")
        for hit in hits:
            doc = await self.store.get_document(str(hit.get("doc_id")), project_id=self.project_id)
            if doc is None:
                continue
            excerpt = _excerpt(str(hit.get("snippet") or "").replace("**", ""))
            self._passage(doc.id, doc.title, doc.source_uri, doc.ingested_at, excerpt)

    async def _observe_fetch(self, result: ToolResult, data: dict[str, Any]) -> None:
        if result.skipped:
            return
        excerpt = _excerpt(str(data.get("excerpt") or ""))
        if not result.ok or not excerpt:
            self._flag("source_blocked")
            return
        doc_id = str(data.get("doc_id"))
        doc = await self.store.get_document(doc_id, project_id=self.project_id)
        ingested = doc.ingested_at if doc else utcnow()
        self._passage(
            doc_id, str(data.get("title") or ""), str(data.get("url") or ""), ingested, excerpt
        )

    async def _build(
        self, passages: list[CitedPassage], keep: set[str] | None
    ) -> ExecutionProvenance:
        freshness = {k: v for k, v in self.prov.data_freshness.items() if keep is None or k in keep}
        flags = list(self.prov.uncertainty_flags)
        if any(utcnow() - ts > STALE_AFTER for ts in freshness.values()) and (
            "stale_source" not in flags
        ):
            flags.append("stale_source")
        total = 0
        for source_id in freshness:
            if source_id.startswith("ds_") and (
                ds := await self.store.get_dataset(source_id, project_id=self.project_id)
            ):
                total += ds.row_count
        return self.prov.model_copy(
            update={
                "passages": passages,
                "data_freshness": freshness,
                "uncertainty_flags": flags,
                "total_rows": total or None,
            },
            deep=True,
        )

    def raw(self) -> ExecutionProvenance:
        """Everything collected so far, for persisting across an approval pause."""
        return self.prov.model_copy(update={"passages": list(self._passages.values())}, deep=True)

    async def for_view(self, source_ids: list[str]) -> ExecutionProvenance:
        keep = set(source_ids) or None
        chosen = [p for p in self._passages.values() if keep is None or p.source_id in keep]
        numbered = [p.model_copy(update={"citation_index": i}) for i, p in enumerate(chosen, 1)]
        return await self._build(numbered, None if keep is None else keep)

    async def finalize(self, cited_ids: list[str], unverified: list[str]) -> ExecutionProvenance:
        """Passages numbered by the answer's citation order: pill [N] is cited_ids[N-1]."""
        if unverified:
            self._flag("unverified_claim")
        numbered = [
            self._passages[sid].model_copy(update={"citation_index": i})
            for i, sid in enumerate(cited_ids, 1)
            if sid in self._passages
        ]
        return await self._build(numbered, set(cited_ids) or None)

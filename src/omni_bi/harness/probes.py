"""Routing probes: cheap, bounded, visible look-ups that tell the router where evidence lives.

Each probe runs as its own timeline step so the user sees what was checked and what was found.
"""

from __future__ import annotations

import itertools
import re
from dataclasses import dataclass

from omni_bi.harness.events import StepRecorder
from omni_bi.harness.intents import terms, words
from omni_bi.models import ActivityDetail, Dataset, SearchHit
from omni_bi.plugins.protocols import PluginContext
from omni_bi.plugins.registry import PluginRegistry

MAX_VALUE_PROBE_COLUMNS = 6
MAX_VALUE_PROBE_DISTINCT = 500
DOC_PROBE_LIMIT = 5


@dataclass
class DatasetMatch:
    dataset: Dataset
    schema_terms: list[str]
    values: list[str]

    @property
    def score(self) -> float:
        return len(self.schema_terms) + 2.0 * len(self.values)


async def probe_datasets(
    recorder: StepRecorder, ctx: PluginContext, prompt: str, datasets: list[Dataset]
) -> list[DatasetMatch]:
    async with recorder.step(
        "probe", "Matching the question to dataset columns and values"
    ) as step:
        if not datasets:
            step.status, step.summary = "skipped", "No datasets registered"
            return []
        prompt_terms = terms(prompt)
        raw = words(prompt)
        probe_terms = sorted({*raw, *(f"{a} {b}" for a, b in itertools.pairwise(raw))})
        matches: list[DatasetMatch] = []
        for ds in datasets:
            vocab = set(terms(ds.name.replace("_", " ")))
            for col in ds.columns:
                vocab |= set(terms(col.name.replace("_", " ")))
            schema_hits = sorted(vocab & set(prompt_terms))
            values = await _value_probe(ctx, ds, probe_terms)
            if schema_hits or values:
                matches.append(DatasetMatch(ds, schema_hits, values))
        matches.sort(key=lambda m: m.score, reverse=True)
        step.summary = (
            f"{len(matches)} of {len(datasets)} dataset(s) match"
            if matches
            else f"None of {len(datasets)} dataset(s) mention these terms"
        )
        step.details = [
            ActivityDetail(
                label=m.dataset.name,
                value="; ".join(
                    filter(
                        None,
                        [
                            f"columns: {', '.join(m.schema_terms)}" if m.schema_terms else "",
                            f"values: {', '.join(m.values[:6])}" if m.values else "",
                        ],
                    )
                ),
            )
            for m in matches[:5]
        ]
        return matches


async def _value_probe(ctx: PluginContext, ds: Dataset, probe_terms: list[str]) -> list[str]:
    text_cols = [
        c.name
        for c in ds.columns
        if c.dtype.upper().startswith("VARCHAR") and c.distinct_count <= MAX_VALUE_PROBE_DISTINCT
    ][:MAX_VALUE_PROBE_COLUMNS]
    safe_terms = [t for t in probe_terms if re.fullmatch(r"[a-z0-9 ]{2,40}", t)][:40]
    if not text_cols or not safe_terms:
        return []
    in_list = ", ".join(f"'{t}'" for t in safe_terms)
    parts = [
        f'SELECT DISTINCT CAST("{c}" AS VARCHAR) AS v FROM "{ds.name}" '
        f'WHERE lower(CAST("{c}" AS VARCHAR)) IN ({in_list})'
        for c in text_cols
        if '"' not in c
    ]
    try:
        result = await ctx.analytics.execute_readonly_sql(
            " UNION ".join(parts),
            row_limit=20,
            timeout_seconds=min(5, ctx.settings.sql_timeout_seconds),
        )
    except Exception:
        return []
    return sorted({str(row[0]) for row in result.rows})


async def probe_documents(
    recorder: StepRecorder, ctx: PluginContext, prompt: str
) -> list[SearchHit]:
    async with recorder.step("probe", "Searching workspace documents") as step:
        if await ctx.store.count_documents(project_id=ctx.project_id) == 0:
            step.status, step.summary = "skipped", "No documents ingested"
            return []
        try:
            embedding: list[float] | None = (await ctx.llm.embed([prompt]))[0]
        except Exception:
            embedding = None
        query = " ".join(terms(prompt)) or prompt
        found = await ctx.store.search_documents(
            query, embedding, DOC_PROBE_LIMIT, project_id=ctx.project_id
        )
        cutoff = ctx.settings.route_semantic_max_distance
        hits = [h for h in found if h.match != "semantic" or (h.distance or 1.0) <= cutoff]
        weak = len(found) - len(hits)
        step.summary = (
            f"{len(hits)} relevant document(s)" if hits else "No relevant documents"
        ) + (f"; ignored {weak} weak semantic match(es)" if weak else "")
        step.details = [ActivityDetail(label=h.doc_id, value=h.title[:160]) for h in hits]
        return hits


async def probe_web(
    registry: PluginRegistry, recorder: StepRecorder, ctx: PluginContext, prompt: str
) -> list[dict[str, str]]:
    tool = registry.tools.get("web_search")
    async with recorder.step("probe", "Searching the public web") as step:
        if tool is None:
            step.status, step.summary = "skipped", "web_search tool not installed"
            return []
        result = await tool.execute(ctx, tool.InputSchema.model_validate({"query": prompt[:300]}))
        step.status = "skipped" if result.skipped else ("ok" if result.ok else "error")
        step.summary, step.details = result.summary, result.details
        return (
            list(result.data.get("results", []))
            if result.ok and isinstance(result.data, dict)
            else []
        )

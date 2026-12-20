"""Learn from verified execution and explicit user feedback, never from source content."""

import asyncio
import hashlib
import logging
import re
from collections.abc import Coroutine, Sequence
from dataclasses import dataclass
from typing import Any

from omni_bi.harness.intents import terms
from omni_bi.learning_models import Playbook, PlaybookStep, ProjectMemoryEntry, SqlFailureKind
from omni_bi.models import ApprovalRequest, Decision, Run, RunEvent, utcnow
from omni_bi.project_models import AdaptationRecord
from omni_bi.redact import redact_text
from omni_bi.store.base import MetadataStore

log = logging.getLogger(__name__)

_SQL_LESSONS: dict[SqlFailureKind, tuple[str, str]] = {
    "conversion": (
        "Recover from SQL conversion errors",
        "Check the source column type and normalize invalid values before casting. Use "
        "TRY_CAST(column AS target_type) when invalid entries should become NULL; count and "
        "disclose those missing values before aggregating.",
    ),
    "binding": (
        "Check SQL column and table bindings",
        "Check the scoped dataset profiles before retrying. Use the actual registered table and "
        "column names, qualifying ambiguous columns with their table aliases.",
    ),
    "syntax": (
        "Check DuckDB SELECT syntax",
        "Use DuckDB syntax for a single read-only SELECT. Check the projection, aliases, and "
        "clause order before retrying.",
    ),
}
_BUILTIN_STEPS = frozenset(
    {
        "list_sources",
        "duckdb_sql",
        "doc_search",
        "web_fetch",
        "web_search",
        "lookup_semantic",
        "create_view",
        "record_decision",
        "export_report",
        "webhook",
    }
)


def _key(prefix: str, *parts: str) -> str:
    digest = hashlib.sha256("\0".join(parts).encode()).hexdigest()[:32]
    return f"{prefix}_{digest}"


@dataclass(frozen=True)
class Observation:
    tool: str
    ok: bool
    sql: str
    purpose: str
    failure: str


def observations(events: Sequence[RunEvent]) -> list[Observation]:
    calls: dict[str, dict[str, Any]] = {}
    result: list[Observation] = []
    for event in events:
        payload = event.payload
        step = payload.get("step_id")
        if not isinstance(step, str):
            continue
        if event.event_type == "tool_call":
            calls[step] = payload
        elif event.event_type == "tool_result" and (call := calls.pop(step, None)):
            tool = payload.get("tool")
            if tool != call.get("tool") or tool not in _BUILTIN_STEPS:
                continue
            details = {item["label"]: item["value"] for item in call.get("details", [])}
            result.append(
                Observation(
                    tool=tool,
                    ok=payload.get("ok") is True,
                    sql=details.get("SQL", ""),
                    purpose=details.get("Purpose", "").casefold().strip(),
                    failure=payload.get("sql_failure") or "",
                )
            )
    return result


def _same_query(failed: Observation, recovered: Observation, tables: set[str]) -> bool:
    old, new = failed.sql.casefold(), recovered.sql.casefold()
    if not old or not new or old == new:
        return False
    if failed.purpose and failed.purpose == recovered.purpose:
        return True
    if re.sub(r"\btry_cast\b", "cast", new) == old:
        return True
    same_table = any(
        re.search(rf"\b{re.escape(table)}\b", old) and re.search(rf"\b{re.escape(table)}\b", new)
        for table in tables
    )
    # A different measure on the same table is not a recovery.
    if not same_table:
        return False
    old_terms, new_terms = set(terms(old)) - tables, set(terms(new)) - tables
    return bool(old_terms and len(old_terms & new_terms) / len(old_terms | new_terms) >= 0.65)


class Reflector:
    def __init__(self, store: MetadataStore) -> None:
        self.store = store
        self.tasks: set[asyncio.Task[None]] = set()

    def submit(self, work: Coroutine[Any, Any, None]) -> None:
        async def guarded() -> None:
            try:
                await work
            except Exception:
                log.exception("Could not record a learning observation")

        task = asyncio.create_task(guarded(), name="reflector")
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def drain(self) -> None:
        while self.tasks:
            await asyncio.gather(*tuple(self.tasks))

    async def on_run_finished(self, run_id: str) -> None:
        run = await self.store.get_run(run_id)
        if run is None or run.status != "completed":
            return
        calls = observations(await self.store.list_events(run_id))
        tables = {
            ds.name.casefold() for ds in await self.store.list_datasets(project_id=run.project_id)
        }
        pending: list[Observation] = []
        for call in calls:
            if call.tool != "duckdb_sql":
                continue
            if not call.ok:
                if call.failure in _SQL_LESSONS:
                    pending.append(call)
                continue
            matching = [prior for prior in pending if _same_query(prior, call, tables)]
            for prior in matching:
                for failure, (title, advice) in _SQL_LESSONS.items():
                    if prior.failure == failure:
                        await self._sql_rule(run, failure, title, advice)
                pending.remove(prior)
        await self.store.refresh_working_brief(run.project_id)

    async def _sql_rule(self, run: Run, failure: SqlFailureKind, title: str, advice: str) -> None:
        keywords = sorted(set(terms(run.prompt)))[:12]
        now = utcnow()
        memory = ProjectMemoryEntry(
            id=_key("mem", run.project_id, failure, *keywords),
            project_id=run.project_id,
            kind="sql_pattern",
            title=title,
            rule_text=advice,
            trigger_keywords=keywords,
            evidence_run_ids=[run.id],
            origin="auto_learned",
            created_at=now,
            updated_at=now,
        )
        await self._record_rule(memory, "Learned from a failed SQL query and its successful retry")

    async def on_rejection(self, run: Run, approval: ApprovalRequest) -> None:
        if approval.status == "rejected" and approval.note:
            await self._propose(
                run.project_id,
                run.id,
                approval.id,
                "Lesson from a rejected approval",
                approval.note,
            )

    async def on_outcome(self, decision: Decision) -> None:
        if decision.outcome_status in {"partial", "wrong"} and decision.lessons_learned:
            await self._propose(
                decision.project_id,
                decision.run_id,
                decision.id,
                "Lesson from a reviewed decision",
                decision.lessons_learned,
            )

    async def _propose(
        self, project_id: str, run_id: str, source_id: str, title: str, note: str
    ) -> None:
        text = redact_text(note, 1_200)
        if not text:
            return
        now = utcnow()
        memory = ProjectMemoryEntry(
            id=_key("mem", project_id, source_id, text),
            project_id=project_id,
            kind="judgment_rule",
            title=title,
            rule_text=text,
            evidence_run_ids=[run_id],
            origin="auto_learned",
            status="pending_approval",
            created_at=now,
            updated_at=now,
        )
        await self._record_rule(memory, "Proposed a judgment rule from explicit user feedback")

    async def _record_rule(self, memory: ProjectMemoryEntry, summary: str) -> None:
        kind = "sql_pattern" if memory.kind == "sql_pattern" else "judgment_rule"
        await self.store.add_learned_memory(
            memory,
            AdaptationRecord(
                id=_key("adp", memory.id),
                project_id=memory.project_id,
                kind=kind,
                summary=summary,
                status=memory.status,
                target_id=memory.id,
                after_json=memory.model_dump(mode="json"),
                evidence_run_ids=memory.evidence_run_ids,
                created_at=memory.created_at,
            ),
        )

    async def build_playbook(self, run: Run, name: str) -> Playbook | None:
        calls = observations(await self.store.list_events(run.id))
        successful = [call for call in calls if call.ok]
        if len(successful) < 3:
            return None
        return Playbook(
            id=_key("plb", run.project_id, run.id),
            project_id=run.project_id,
            name=redact_text(name.replace("_", " "), 100),
            description="Repeat the successful tool sequence from an endorsed investigation.",
            trigger_pattern=redact_text(run.prompt, 400),
            steps=[
                PlaybookStep(
                    step_index=i, plugin_name=call.tool, purpose="Repeat this verified step"
                )
                for i, call in enumerate(successful, start=1)
            ],
            source_run_id=run.id,
            created_at=utcnow(),
        )

    async def save_playbook(self, item: Playbook) -> None:
        await self.store.draft_playbook(
            item,
            AdaptationRecord(
                id=_key("adp", item.id),
                project_id=item.project_id,
                kind="playbook_draft",
                summary="Drafted from the successful steps of an endorsed run",
                target_id=item.id,
                after_json=item.model_dump(mode="json"),
                evidence_run_ids=[item.source_run_id] if item.source_run_id else [],
                created_at=item.created_at,
            ),
        )

    async def on_endorsement(self, run: Run, name: str) -> None:
        if draft := await self.build_playbook(run, name):
            await self.save_playbook(draft)

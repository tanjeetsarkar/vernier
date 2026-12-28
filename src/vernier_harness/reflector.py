"""Pillar 7: Hermes-style Self-Learning Reflector drafting `SKILL.md` proposals.

Prompt-Injection Firewall: reads ONLY structured `run_events` metadata (`tool_call`,
`tool_result`, `sql_failure`, `approval_resolved`, `decision_outcome`) and explicit human
feedback notes — NEVER raw web HTML, document chunks, or arbitrary tool stdout/summaries.
Drafts are ALWAYS written with `origin='learned'`, `status='draft'`, `trust_tier='tier_a_declarative'`.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from typing import Any

import yaml

from vernier_contracts.batches import LearningCompletedEvent
from vernier_contracts.streams import (
    GROUP_REFLECTOR_WORKERS,
    STREAM_DLQ,
    STREAM_LEARNING_COMPLETED,
    decode_stream_fields,
    decode_stream_value,
)
from vernier_harness.pg_store import HarnessPgStore

log = logging.getLogger(__name__)

_SAFE_TOKEN_RE = re.compile(r"[^a-z0-9_-]+")
_PRIVATE_REF_RE = re.compile(r"\b(?:prj|run|doc|ds|dec|ent|blob)_[\w-]+\b|https?://\S+", re.I)
_WORD_RE = re.compile(r"[a-z0-9_]+")
_ALLOWED_TOOL_RE = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")

_SQL_TEMPLATES: dict[str, tuple[str, str]] = {
    "conversion": (
        "SQL Conversion Recovery",
        "Check column types before casting. Prefer `TRY_CAST(column AS target_type)` when "
        "invalid values should become `NULL`, and explicitly count/report NULL coercions "
        "before aggregating.",
    ),
    "binding": (
        "SQL Column & Table Binding Check",
        "Inspect active dataset schemas via `list_sources` before retrying. Use exact registered "
        "table and column identifiers and qualify ambiguous columns with aliases.",
    ),
    "syntax": (
        "DuckDB SELECT Syntax Recovery",
        "Emit a single read-only DuckDB `SELECT` (or `WITH ... SELECT`) statement. Verify "
        "projections, aliases, quoting, and `GROUP BY` / `ORDER BY` clauses before retrying.",
    ),
}


def _slug(raw: str, *, fallback: str = "pattern") -> str:
    clean = _SAFE_TOKEN_RE.sub("-", raw.strip().lower()).strip("-")
    clean = re.sub(r"-{2,}", "-", clean)[:40].strip("-")
    return clean if (clean and clean[0].isalnum()) else fallback


def _sanitize_feedback(note: str) -> str:
    cleaned = _PRIVATE_REF_RE.sub("[redacted-ref]", note.strip())
    return re.sub(r"\s+", " ", cleaned)[:1200]


def _sql_terms(sql_text: str) -> set[str]:
    stop = {"select", "from", "where", "as", "and", "or", "group", "by", "order", "limit"}
    return {t for t in _WORD_RE.findall(sql_text.casefold()) if t not in stop}


def _is_same_sql_recovery(
    failed_sql: str,
    failed_purpose: str,
    ok_sql: str,
    ok_purpose: str,
    tables: set[str],
) -> tuple[bool, str]:
    old, new = failed_sql.casefold(), ok_sql.casefold()
    if not old or not new or old == new:
        return False, ""
    matched_table = next(
        (
            t
            for t in sorted(tables)
            if re.search(rf"\b{re.escape(t)}\b", old) and re.search(rf"\b{re.escape(t)}\b", new)
        ),
        "",
    )
    if failed_purpose and failed_purpose == ok_purpose:
        return True, matched_table
    if re.sub(r"\btry_cast\b", "cast", new) == old:
        return True, matched_table
    if not matched_table:
        return False, ""
    old_t = _sql_terms(old) - tables
    new_t = _sql_terms(new) - tables
    if old_t and len(old_t & new_t) / len(old_t | new_t) >= 0.6:
        return True, matched_table
    return False, ""


def _render_skill_md(title: str, description: str, body: str, allowed_tools: list[str]) -> str:
    frontmatter = yaml.safe_dump(
        {
            "name": _slug(title),
            "description": description,
            "allowed-tools": list(allowed_tools),
        },
        sort_keys=False,
        allow_unicode=False,
    ).strip()
    return f"---\n{frontmatter}\n---\n\n# {title}\n\n{body}\n"


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def analyze_sql_recoveries(
    events: list[dict[str, Any]], tables: list[str]
) -> list[tuple[str, str]]:
    """Return deduplicated `(sql_failure_kind, matched_table)` recoveries from structured events."""
    table_set = set(tables)
    calls: dict[str, dict[str, Any]] = {}
    pending: list[tuple[str, str, str]] = []
    recoveries: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for ev in events:
        step = str(ev.get("step_id") or "")
        if not step:
            continue
        if ev.get("event_type") == "tool_call":
            calls[step] = ev
        elif ev.get("event_type") == "tool_result" and (call := calls.pop(step, None)):
            tool = str(ev.get("tool") or "")
            if tool != "duckdb_sql" or call.get("tool") != "duckdb_sql":
                continue
            raw_details = call.get("details")
            details: dict[str, Any] = raw_details if isinstance(raw_details, dict) else {}
            sql = str(details.get("sql") or "")
            purpose = str(details.get("purpose") or "").casefold().strip()
            if ev.get("ok") is not True:
                failure = str(ev.get("sql_failure") or "")
                if failure in _SQL_TEMPLATES:
                    pending.append((failure, sql, purpose))
                continue
            for prior in list(pending):
                failure, bad_sql, bad_purpose = prior
                matched, tbl = _is_same_sql_recovery(bad_sql, bad_purpose, sql, purpose, table_set)
                if matched:
                    key = (failure, tbl or "general")
                    if key not in seen:
                        seen.add(key)
                        recoveries.append(key)
                    pending.remove(prior)
    return recoveries


class ReflectorWorker:
    """Consumes `vernier:learning:completed` and drafts review-gated `SKILL.md` proposals."""

    def __init__(
        self,
        *,
        pg: HarnessPgStore,
        redis_client: Any,
        consumer_name: str,
        claim_idle_ms: int = 120_000,
        reap_interval_seconds: float = 30.0,
        max_deliveries: int = 5,
    ) -> None:
        self.pg = pg
        self.redis = redis_client
        self.consumer_name = consumer_name
        self.claim_idle_ms = claim_idle_ms
        self.reap_interval_seconds = reap_interval_seconds
        self.max_deliveries = max_deliveries

    async def handle_event(self, event: LearningCompletedEvent) -> int:
        """Process one learning event. Returns count of drafted/updated skills."""
        drafted = 0
        if event.trigger == "run_completed":
            loaded = await self.pg.load_structured_run_observations(event.run_id)
            if loaded is None:
                return 0
            project_id, events, tables = loaded
            # Trigger 1: SQL error -> verified recovery
            for failure, tbl in analyze_sql_recoveries(events, tables):
                title, advice = _SQL_TEMPLATES[failure]
                pattern = _slug(f"{tbl}-{failure}")
                plugin_id = f"sql-recovery-{pattern}"[:64].strip("-")
                desc = f"Avoid recurring {failure} SQL errors on {tbl}."
                body = (
                    f"When querying `{tbl}`, a previous run recovered from a `{failure}` error.\n\n"
                    f"## Recovery Guidance\n{advice}\n"
                )
                md = _render_skill_md(title, desc, body, ["duckdb_sql", "list_sources"])
                if await self.pg.upsert_learned_skill_draft(
                    plugin_id=plugin_id,
                    display_name=f"{title} ({tbl})",
                    project_id=project_id,
                    skill_name=plugin_id,
                    description=desc,
                    skill_md=md,
                    bundle_sha256=_sha256(md),
                    allowed_tools=["duckdb_sql", "list_sources"],
                    trigger=f"sql_recovery:{failure}:{tbl}",
                    evidence_run_ids=[event.run_id],
                ):
                    drafted += 1

            # Trigger 2: Recurring successful multi-step tool sequence (3+ times in project)
            for seq, run_ids in await self.pg.find_repeated_tool_sequences(
                project_id, min_count=3
            ):
                safe_seq = [t for t in seq if _ALLOWED_TOOL_RE.match(t)]
                if len(safe_seq) < 2:
                    continue
                sig_hash = hashlib.sha256(",".join(safe_seq).encode("utf-8")).hexdigest()[:10]
                plugin_id = f"workflow-{sig_hash}"
                steps_md = "\n".join(f"{i}. `{t}`" for i, t in enumerate(safe_seq, start=1))
                desc = f"Repeated verified tool sequence ({len(safe_seq)} steps, {len(run_ids)} runs)."
                body = (
                    "Follow this verified workflow when performing comparable investigations:\n\n"
                    f"{steps_md}\n\n"
                    "Always verify citations against tool outputs and honor normal HITL approvals.\n"
                )
                allowed = sorted(set(safe_seq))
                md = _render_skill_md(f"Workflow {sig_hash}", desc, body, allowed)
                if await self.pg.upsert_learned_skill_draft(
                    plugin_id=plugin_id,
                    display_name=f"Learned Workflow ({len(safe_seq)} steps)",
                    project_id=project_id,
                    skill_name=plugin_id,
                    description=desc,
                    skill_md=md,
                    bundle_sha256=_sha256(md),
                    allowed_tools=allowed,
                    trigger="repeated_sequence",
                    evidence_run_ids=run_ids,
                ):
                    drafted += 1
        elif event.trigger in ("approval_rejected", "decision_outcome"):
            # Trigger 3: Explicit human rejection or decision-outcome feedback note.
            note = _sanitize_feedback(event.feedback_note or "")
            if not note:
                return 0
            source_hash = hashlib.sha256(
                f"{event.project_id}:{event.trigger}:{event.source_id or event.run_id}".encode()
            ).hexdigest()[:10]
            plugin_id = f"feedback-{source_hash}"
            label = (
                "Approval Feedback Rule"
                if event.trigger == "approval_rejected"
                else "Decision Outcome Lesson"
            )
            desc = f"Reviewer guidance captured from {event.trigger.replace('_', ' ')}."
            body = f"Apply this human-provided guidance on future runs:\n\n> {note}\n"
            md = _render_skill_md(label, desc, body, ["list_sources", "doc_search"])
            if await self.pg.upsert_learned_skill_draft(
                plugin_id=plugin_id,
                display_name=label,
                project_id=event.project_id,
                skill_name=plugin_id,
                description=desc,
                skill_md=md,
                bundle_sha256=_sha256(md),
                allowed_tools=["list_sources", "doc_search"],
                trigger=event.trigger,
                evidence_run_ids=[event.run_id],
            ):
                drafted += 1
        return drafted

    async def _delivery_count(self, entry_id: str) -> int:
        try:
            rows = await self.redis.xpending_range(
                STREAM_LEARNING_COMPLETED,
                GROUP_REFLECTOR_WORKERS,
                min=entry_id,
                max=entry_id,
                count=1,
            )
            if rows:
                return int(rows[0].get("times_delivered", 1))
        except Exception:
            pass
        return 1

    async def _send_dlq(self, entry_id: str, fields: dict[str, str], error: str) -> None:
        await self.redis.xadd(
            STREAM_DLQ,
            {
                "origin_stream": STREAM_LEARNING_COMPLETED,
                "origin_entry_id": entry_id,
                "payload": json.dumps(fields, separators=(",", ":")),
                "error": error[:1000],
            },
            maxlen=10_000,
            approximate=True,
        )

    async def _process_entry(self, eid: str, fields: dict[str, str]) -> str:
        deliveries = await self._delivery_count(eid)
        if deliveries > self.max_deliveries:
            await self._send_dlq(eid, fields, f"exceeded max deliveries ({self.max_deliveries})")
            await self.redis.xack(STREAM_LEARNING_COMPLETED, GROUP_REFLECTOR_WORKERS, eid)
            return "dlq"
        try:
            payload = (
                LearningCompletedEvent.model_validate_json(fields["event"])
                if "event" in fields
                else LearningCompletedEvent(
                    run_id=fields["run_id"],
                    project_id=fields["project_id"],
                )
            )
            count = await self.handle_event(payload)
            if count:
                log.info(
                    "reflector.drafted run_id=%s trigger=%s count=%d",
                    payload.run_id,
                    payload.trigger,
                    count,
                )
            await self.redis.xack(STREAM_LEARNING_COMPLETED, GROUP_REFLECTOR_WORKERS, eid)
            return "ok"
        except Exception as exc:
            log.exception("Reflector failed on entry %s", eid)
            if deliveries >= self.max_deliveries:
                await self._send_dlq(eid, fields, f"reflector error: {exc}")
                await self.redis.xack(STREAM_LEARNING_COMPLETED, GROUP_REFLECTOR_WORKERS, eid)
                return "dlq"
            return "retrying"

    async def reap_once(self, *, min_idle_ms: int | None = None) -> list[str]:
        idle = min_idle_ms if min_idle_ms is not None else self.claim_idle_ms
        res = await self.redis.xautoclaim(
            STREAM_LEARNING_COMPLETED,
            GROUP_REFLECTOR_WORKERS,
            self.consumer_name,
            min_idle_time=idle,
            start_id="0-0",
            count=10,
        )
        messages = res[1] if len(res) > 1 else []
        outcomes: list[str] = []
        for raw_id, raw_fields in messages:
            if raw_fields is None:
                continue
            eid = decode_stream_value(raw_id)
            fields = decode_stream_fields(raw_fields)
            outcomes.append(await self._process_entry(eid, fields))
        return outcomes

    async def run_loop(self, stop_event: asyncio.Event, *, block_ms: int = 1000) -> None:
        loop = asyncio.get_running_loop()
        next_reap = loop.time() + self.reap_interval_seconds
        while not stop_event.is_set():
            if loop.time() >= next_reap:
                next_reap = loop.time() + self.reap_interval_seconds
                try:
                    await self.reap_once()
                except Exception as exc:
                    log.warning("Reflector XAUTOCLAIM reap failed: %s", exc)
            resp = await self.redis.xreadgroup(
                GROUP_REFLECTOR_WORKERS,
                self.consumer_name,
                {STREAM_LEARNING_COMPLETED: ">"},
                count=1,
                block=block_ms,
            )
            if not resp:
                continue
            for _stream, messages in resp:
                for raw_id, raw_fields in messages:
                    eid = decode_stream_value(raw_id)
                    fields = decode_stream_fields(raw_fields)
                    await self._process_entry(eid, fields)

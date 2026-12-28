"""Pillar 6: Pre-commit citation scrubbing, schema extraction, and numeric consistency check."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from vernier_harness.llm import HarnessLLMClient, MockHarnessLLM

EVIDENCE_ID_RE = re.compile(r"\b(?:doc|ds|viz|dec)_[0-9a-f]{32}\b")
_DECISION_HINTS = ("should we", "recommend", "decision", "next step", "shift", "invest")


@dataclass
class VerificationResult:
    answer: str
    unverified_ids: list[str]
    sql_results: list[dict[str, Any]]
    doc_snippets: list[dict[str, Any]]
    uncertainty_flags: list[str] = field(default_factory=list)


def extract_tool_outputs(
    messages: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    sql_results: list[dict[str, Any]] = []
    doc_snippets: list[dict[str, Any]] = []
    for msg in messages:
        if msg.get("role") != "tool":
            continue
        raw = msg.get("content")
        if not isinstance(raw, str) or not raw.startswith("{"):
            continue
        try:
            body = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if not isinstance(body, dict) or not body.get("ok"):
            continue
        tool = body.get("tool")
        data = body.get("data")
        if not isinstance(data, dict):
            continue
        if (
            tool == "duckdb_sql"
            and isinstance(data.get("columns"), list)
            and isinstance(data.get("rows"), list)
        ):
            sql_results.append({**data, "source_ids": list(body.get("citations") or [])})
        elif tool == "doc_search" and isinstance(data.get("hits"), list):
            doc_snippets.extend(h for h in data["hits"] if isinstance(h, dict))
        elif tool == "web_fetch" and data.get("doc_id"):
            doc_snippets.append(
                {
                    "doc_id": data["doc_id"],
                    "title": data.get("title", ""),
                    "source_uri": data.get("url", ""),
                    "snippet": str(data.get("excerpt") or "")[:300],
                }
            )
    return sql_results, doc_snippets


async def verify_before_commit(
    *,
    prompt: str,
    answer: str,
    messages: list[dict[str, Any]],
    observed_ids: set[str],
    llm: HarnessLLMClient | None = None,
) -> VerificationResult:
    """Scrub fabricated evidence IDs, collect structured evidence, and run optional numeric check."""
    mentioned = list(dict.fromkeys(EVIDENCE_ID_RE.findall(answer)))
    unverified = [eid for eid in mentioned if eid not in observed_ids]
    cleaned = answer
    for bad in unverified:
        cleaned = cleaned.replace(bad, "unverified-source")

    sql_results, doc_snippets = extract_tool_outputs(messages)
    flags: list[str] = ["unverified_claim"] if unverified else []

    is_decision = any(hint in prompt.lower() for hint in _DECISION_HINTS)
    if (
        is_decision
        and sql_results
        and llm is not None
        and not isinstance(llm, MockHarnessLLM)
    ):
        mismatch = await _numeric_consistency_check(llm, cleaned, sql_results)
        if mismatch and "unverified_claim" not in flags:
            flags.append("unverified_claim")

    return VerificationResult(
        answer=cleaned,
        unverified_ids=unverified,
        sql_results=sql_results,
        doc_snippets=doc_snippets,
        uncertainty_flags=flags,
    )


async def _numeric_consistency_check(
    llm: HarnessLLMClient, answer: str, sql_results: list[dict[str, Any]]
) -> bool:
    """Return True if a fast-tier check flags numbers in `answer` contradicting SQL outputs."""
    sample = json.dumps(sql_results[-3:], default=str)[:3_000]
    try:
        resp = await llm.chat(
            [
                {
                    "role": "system",
                    "content": (
                        "Reply with exactly OK if the numbers in the draft answer match the SQL "
                        "tool outputs, or MISMATCH if any cited number contradicts the SQL rows."
                    ),
                },
                {
                    "role": "user",
                    "content": f"SQL OUTPUTS:\n{sample}\n\nDRAFT ANSWER:\n{answer[:2_000]}",
                },
            ],
            [],
            tier="fast",
            temperature=0.0,
        )
        return "MISMATCH" in (resp.content or "").upper()
    except Exception:
        return False

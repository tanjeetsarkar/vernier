"""Project-local source reliability derived from bounded, typed observations."""

from __future__ import annotations

import ipaddress
import logging
import re
from collections.abc import Callable, Iterable
from datetime import datetime
from time import monotonic
from typing import Literal, Protocol
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field

SourceOutcome = Literal["success", "blocked", "failure"]
_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}")
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
log = logging.getLogger(__name__)


class SourceTelemetry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: str
    source_key: str
    entity_type: str
    total_calls: int = 0
    success_calls: int = 0
    blocked_calls: int = 0
    cited_in_decisions: int = 0
    avg_latency_ms: float = 0.0
    reliability_score: float = Field(default=0.5, ge=0, le=1)
    demoted: bool = False
    updated_at: datetime


class TelemetryStore(Protocol):
    async def list_source_telemetry(self, project_id: str) -> list[SourceTelemetry]: ...

    async def record_source_call(
        self,
        project_id: str,
        source_key: str,
        entity_type: str,
        outcome: SourceOutcome,
        latency_ms: float,
        *,
        run_id: str | None = None,
        observation_id: str | None = None,
    ) -> None: ...

    async def attach_source_evidence(
        self, project_id: str, document_id: str, source_keys: set[str]
    ) -> None: ...

    async def record_source_citations(
        self, project_id: str, decision_id: str, source_keys: set[str], document_ids: set[str]
    ) -> None: ...


def domain_source_key(url: str) -> str | None:
    """Normalize only the host; never keep credentials, query, path, port, or fragment."""
    try:
        parsed = urlsplit(url)
        host = parsed.hostname
        if parsed.scheme not in {"http", "https"} or not host or parsed.username is not None:
            return None
        host = host.removesuffix(".")
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            host = host.encode("idna").decode("ascii").lower()
            if not (
                "." in host
                and len(host) <= 253
                and all(_LABEL.fullmatch(label) for label in host.split("."))
                and not host.endswith((".localhost", ".local", ".internal"))
            ):
                return None
            return f"domain:{host}"
        return f"domain:{ip.compressed}" if ip.is_global and "%" not in host else None
    except (UnicodeError, ValueError):
        return None


def named_source_key(kind: Literal["plugin", "provider"], name: object) -> str | None:
    return f"{kind}:{name}" if isinstance(name, str) and _NAME.fullmatch(name) else None


def valid_source_key(key: str) -> bool:
    kind, _, name = key.partition(":")
    if kind == "domain":
        authority = f"[{name}]" if ":" in name else name
        return domain_source_key(f"https://{authority}") == key
    return kind in {"plugin", "provider"} and bool(_NAME.fullmatch(name))


def exceeds_block_threshold(total: int, blocked: int) -> bool:
    return total >= 5 and blocked * 5 > total * 4


def rank_sources[Candidate](
    candidates: Iterable[Candidate],
    telemetry: Iterable[SourceTelemetry],
    source_key: Callable[[Candidate], str | None],
    *,
    entity_type: str = "*",
) -> list[Candidate]:
    scores = {row.source_key: row for row in telemetry if row.entity_type == entity_type}
    ranked: list[tuple[float, Candidate]] = []
    for candidate in candidates:
        key = source_key(candidate)
        row = scores.get(key) if key is not None else None
        if row is None or not row.demoted:
            ranked.append((row.reliability_score if row is not None else 0.5, candidate))
    ranked.sort(key=lambda item: -item[0])
    return [item[1] for item in ranked]


async def observe_source_call(
    store: TelemetryStore | None,
    project_id: str,
    key: str | None,
    outcome: SourceOutcome,
    started: float,
    *,
    entity_type: str = "*",
    run_id: str | None = None,
    observation_id: str | None = None,
) -> None:
    if store is not None and key is not None:
        try:
            await store.record_source_call(
                project_id,
                key,
                entity_type,
                outcome,
                (monotonic() - started) * 1000,
                run_id=run_id,
                observation_id=observation_id,
            )
        except Exception as exc:
            log.warning("Source telemetry update failed (%s)", type(exc).__name__)

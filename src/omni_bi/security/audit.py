"""Pillar 2 telemetry: append-only security and governance audit events (`audit_events`)."""

from __future__ import annotations

import csv
import io
import json
import logging
import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

from omni_bi.redact import redact_text

log = logging.getLogger(__name__)

AuditAction = Literal[
    "auth.login",
    "auth.failed",
    "user.created",
    "user.updated",
    "user.role_changed",
    "config.updated",
    "provider.updated",
    "provider.deleted",
    "secret.rotated",
    "approval.decided",
    "action.executed",
    "mcp.registered",
    "backup.created",
    "plugin.installed",
    "plugin.approved",
    "plugin.disabled",
    "plugin.rolled_back",
    "plugin.deleted",
    "report.exported",
]
AuditOutcome = Literal["ok", "denied", "error"]

_SENSITIVE_KEY_PARTS = (
    "password",
    "password_hash",
    "api_key",
    "secret",
    "token",
    "authorization",
    "ciphertext",
    "cookie",
    "credential",
)
_REDACTED_KEYS = frozenset({"value"})


class AuditEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_id: str
    timestamp: datetime
    actor_id: str = "system"
    actor_role: str = "system"
    action: AuditAction
    target_type: str = ""
    target_id: str | None = None
    project_id: str | None = None
    outcome: AuditOutcome = "ok"
    details: dict[str, Any] = Field(default_factory=dict)


class AuditStore(Protocol):
    async def append_audit_event(self, event: AuditEvent) -> None: ...

    async def list_audit_events(
        self,
        *,
        action: str | None = None,
        actor_id: str | None = None,
        project_id: str | None = None,
        since: str | None = None,
        limit: int = 100,
    ) -> list[AuditEvent]: ...


def _sanitize_value(key: str, value: Any) -> Any:
    lowered = key.lower()
    if lowered in _REDACTED_KEYS or any(part in lowered for part in _SENSITIVE_KEY_PARTS):
        return "[redacted]"
    if isinstance(value, str):
        return redact_text(value, 300)
    if isinstance(value, Mapping):
        return sanitize_audit_details(value)
    if isinstance(value, list | tuple):
        return [_sanitize_value(key, item) for item in value[:50]]
    if isinstance(value, bool | int | float) or value is None:
        return value
    return redact_text(str(value), 300)


def sanitize_audit_details(details: Mapping[str, Any] | None) -> dict[str, Any]:
    """Strip secrets and truncate large strings before appending an audit record."""
    if not details:
        return {}
    return {str(k): _sanitize_value(str(k), v) for k, v in details.items()}


async def record_audit_event(
    store: AuditStore | None,
    *,
    action: AuditAction,
    actor_id: str = "system",
    actor_role: str = "system",
    target_type: str = "",
    target_id: str | None = None,
    project_id: str | None = None,
    outcome: AuditOutcome = "ok",
    details: Mapping[str, Any] | None = None,
    timestamp: datetime | None = None,
) -> AuditEvent | None:
    """Append an immutable audit event. Soft-fails with a warning if persistence raises."""
    event = AuditEvent(
        event_id=f"aud_{uuid.uuid4().hex[:16]}",
        timestamp=(timestamp or datetime.now(UTC)).astimezone(UTC),
        actor_id=actor_id or "system",
        actor_role=actor_role or "system",
        action=action,
        target_type=target_type,
        target_id=target_id,
        project_id=project_id,
        outcome=outcome,
        details=sanitize_audit_details(details),
    )
    if store is None:
        return None
    try:
        await store.append_audit_event(event)
        return event
    except Exception as exc:
        log.warning("Audit event %s failed (%s)", action, type(exc).__name__)
        return None


def format_audit_jsonl(events: Sequence[AuditEvent]) -> str:
    """Serialize audit events as newline-delimited JSON (JSONL)."""
    return "".join(f"{event.model_dump_json()}\n" for event in events)


def format_audit_csv(events: Sequence[AuditEvent]) -> str:
    """Serialize audit events as RFC 4180 CSV."""
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "event_id",
            "timestamp",
            "actor_id",
            "actor_role",
            "action",
            "target_type",
            "target_id",
            "project_id",
            "outcome",
            "details_json",
        ]
    )
    for event in events:
        writer.writerow(
            [
                event.event_id,
                event.timestamp.isoformat(),
                event.actor_id,
                event.actor_role,
                event.action,
                event.target_type,
                event.target_id or "",
                event.project_id or "",
                event.outcome,
                json.dumps(event.details, sort_keys=True),
            ]
        )
    return buf.getvalue()

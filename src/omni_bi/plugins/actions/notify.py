"""`notify`: Apprise multi-channel notification action (HITL approval required)."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Literal

import apprise
from pydantic import BaseModel, ConfigDict, Field

from omni_bi.models import ActivityDetail
from omni_bi.plugins.protocols import PluginContext, ToolBase, ToolResult
from omni_bi.redact import redact_text
from omni_bi.security.secrets import SecretsCipher, SecretsError

if TYPE_CHECKING:
    from omni_bi.config import Settings

_SEVERITY_TYPE: dict[str, apprise.NotifyType] = {
    "info": apprise.NotifyType.INFO,
    "warning": apprise.NotifyType.WARNING,
    "critical": apprise.NotifyType.FAILURE,
}


def _parse_urls(raw: str | None) -> list[str]:
    if not raw:
        return []
    return [part.strip() for chunk in raw.splitlines() for part in chunk.split(",") if part.strip()]


class NotifyInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=4000)
    severity: Literal["info", "warning", "critical"] = "info"
    decision_id: str | None = Field(default=None, description="Optional linked dec_* ID")


async def _resolve_apprise_urls(ctx: PluginContext) -> list[str]:
    cipher = SecretsCipher(ctx.settings.omni_bi_master_key)
    for scope in (ctx.project_id, "global"):
        ciphertext = await ctx.store.get_encrypted_secret(scope, "apprise_urls")
        if ciphertext is not None:
            return _parse_urls(cipher.decrypt_text(ciphertext))
    env_raw = ctx.settings.apprise_urls.get_secret_value() if ctx.settings.apprise_urls else None
    return _parse_urls(env_raw)


def _send_apprise(urls: list[str], title: str, body: str, severity: str) -> tuple[bool, int]:
    client = apprise.Apprise()
    added = 0
    for url in urls:
        if client.add(url):
            added += 1
    if added == 0:
        return False, 0
    ok = bool(
        client.notify(
            title=title,
            body=body,
            notify_type=_SEVERITY_TYPE.get(severity, apprise.NotifyType.INFO),
        )
    )
    return ok, added


class NotifyAction(ToolBase):
    name = "notify"
    description = (
        "Send an alert notification to configured channels (Slack, Teams, Discord, Telegram, "
        "Email, PagerDuty) via Apprise. Requires explicit user approval before sending."
    )
    InputSchema = NotifyInput
    requires_approval = True
    uses_web = False
    activity_label = "Sending notification"

    def availability(self, settings: Settings) -> str | None:
        raw = settings.apprise_urls.get_secret_value() if settings.apprise_urls else None
        return None if _parse_urls(raw) else "APPRISE_URLS not configured"

    def describe_call(self, params: NotifyInput) -> list[ActivityDetail]:
        details = [
            ActivityDetail(label="Title", value=redact_text(params.title, 120)),
            ActivityDetail(label="Severity", value=params.severity),
        ]
        if params.decision_id:
            details.append(ActivityDetail(label="Decision", value=params.decision_id))
        return details

    async def execute(self, ctx: PluginContext, params: NotifyInput) -> ToolResult:
        try:
            urls = await _resolve_apprise_urls(ctx)
        except SecretsError as exc:
            return ToolResult(ok=False, error=str(exc), summary="Notification secret unavailable")
        if not urls:
            return ToolResult(
                ok=False, error="APPRISE_URLS not configured", summary="Notification unavailable"
            )

        body = params.body
        if params.decision_id:
            decision = await ctx.store.get_decision(params.decision_id)
            if decision is None or decision.project_id != ctx.project_id:
                return ToolResult(ok=False, error="decision not found", summary="Notification failed")
            body = f"{body}\n\nDecision: {decision.title} ({decision.confidence})\n{decision.recommendation}"

        ok, channel_count = await asyncio.to_thread(
            _send_apprise, urls, params.title, body, params.severity
        )
        return ToolResult(
            ok=ok,
            data={"channels": channel_count, "severity": params.severity, "approval_id": ctx.approval_id},
            error=None if ok else "one or more notification channels failed",
            summary=f"Notified {channel_count} channel(s)" if ok else "Notification delivery failed",
        )


PLUGINS = [NotifyAction()]

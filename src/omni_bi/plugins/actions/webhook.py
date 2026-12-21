"""`webhook`: POST a decision summary to the configured WEBHOOK_URL (requires user approval)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, Field

from omni_bi.models import ActivityDetail
from omni_bi.net.egress import EgressError
from omni_bi.plugins.protocols import PluginContext, ToolBase, ToolResult

if TYPE_CHECKING:
    from omni_bi.config import Settings


class WebhookInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision_id: str = Field(description="Exact dec_* ID returned by record_decision")


class WebhookAction(ToolBase):
    name = "webhook"
    description = (
        "POST an existing recorded decision's summary (by exact dec_* ID) to the configured "
        "webhook URL. Call only when the user asks to send or notify; pauses for user approval."
    )
    InputSchema = WebhookInput
    requires_approval = True
    activity_label = "Sending the decision to the webhook"

    def availability(self, settings: Settings) -> str | None:
        return None if settings.webhook_url else "WEBHOOK_URL not configured"

    def describe_call(self, params: WebhookInput) -> list[ActivityDetail]:
        return [ActivityDetail(label="Decision", value=params.decision_id)]

    async def execute(self, ctx: PluginContext, params: WebhookInput) -> ToolResult:
        url = ctx.settings.webhook_url
        if not url:
            return ToolResult(
                ok=False, error="WEBHOOK_URL not configured", summary="Webhook unavailable"
            )
        decision = await ctx.store.get_decision(params.decision_id)
        if decision is None or decision.project_id != ctx.project_id:
            return ToolResult(ok=False, error="decision not found", summary="Webhook failed")
        payload = decision.model_dump(
            mode="json", include={"id", "title", "recommendation", "confidence", "evidence_ids"}
        )
        try:
            status = await ctx.fetcher.post_json(url, payload)
        except EgressError as exc:
            return ToolResult(
                ok=False, error=f"blocked: {exc}", summary="Webhook blocked by egress policy"
            )
        ok = 200 <= status < 300
        return ToolResult(
            ok=ok,
            data={"status_code": status},
            error=None if ok else f"HTTP {status}",
            summary=f"Webhook responded HTTP {status}",
        )


PLUGINS = [WebhookAction()]

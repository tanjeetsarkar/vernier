"""`trigger_workflow`: HMAC-SHA256 signed webhook bridge for n8n / Windmill (HITL approval required)."""

from __future__ import annotations

import hashlib
import hmac
import json
from typing import TYPE_CHECKING, Any

import httpx
from pydantic import BaseModel, ConfigDict, Field

from omni_bi.models import ActivityDetail, utcnow
from omni_bi.net.egress import EgressError
from omni_bi.plugins.protocols import PluginContext, ToolBase, ToolResult
from omni_bi.redact import redact_text
from omni_bi.security.secrets import SecretsCipher, SecretsError

if TYPE_CHECKING:
    from omni_bi.config import Settings

SIGNATURE_HEADER = "X-Vernier-Signature"


def sign_payload(body: bytes, secret: str) -> str:
    """Compute canonical `sha256=<hex>` HMAC signature over exact UTF-8 JSON bytes."""
    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


class TriggerWorkflowInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: str = Field(min_length=1, max_length=2000, description="Concise summary to send")
    decision_id: str | None = Field(default=None, description="Optional linked dec_* ID")
    metrics: dict[str, Any] = Field(default_factory=dict, description="Structured metric snapshot")
    provenance_urls: list[str] = Field(default_factory=list, description="Supporting source URLs")
    event: str = Field(default="vernier.insight", max_length=100, description="Workflow event name")


async def _resolve_secret_value(ctx: PluginContext, key: str, fallback: str | None) -> str | None:
    cipher = SecretsCipher(ctx.settings.omni_bi_master_key)
    for scope in (ctx.project_id, "global"):
        ciphertext = await ctx.store.get_encrypted_secret(scope, key)
        if ciphertext is not None:
            return cipher.decrypt_text(ciphertext)
    return fallback


class TriggerWorkflowAction(ToolBase):
    name = "trigger_workflow"
    description = (
        "Send an HMAC-SHA256 signed JSON event to the configured n8n or Windmill workflow webhook. "
        "Requires explicit user approval before sending."
    )
    InputSchema = TriggerWorkflowInput
    requires_approval = True
    uses_web = False
    activity_label = "Triggering external workflow"

    def availability(self, settings: Settings) -> str | None:
        return None if settings.workflow_webhook_url else "WORKFLOW_WEBHOOK_URL not configured"

    def describe_call(self, params: TriggerWorkflowInput) -> list[ActivityDetail]:
        details = [ActivityDetail(label="Event", value=params.event)]
        if params.decision_id:
            details.append(ActivityDetail(label="Decision", value=params.decision_id))
        details.append(ActivityDetail(label="Summary", value=redact_text(params.summary, 160)))
        return details

    async def execute(self, ctx: PluginContext, params: TriggerWorkflowInput) -> ToolResult:
        try:
            url = await _resolve_secret_value(
                ctx, "workflow_webhook_url", ctx.settings.workflow_webhook_url
            )
            env_secret = (
                ctx.settings.workflow_webhook_secret.get_secret_value()
                if ctx.settings.workflow_webhook_secret
                else None
            )
            secret = await _resolve_secret_value(ctx, "workflow_webhook_secret", env_secret)
        except SecretsError as exc:
            return ToolResult(ok=False, error=str(exc), summary="Workflow secret unavailable")

        if not url:
            return ToolResult(
                ok=False,
                error="WORKFLOW_WEBHOOK_URL not configured",
                summary="Workflow webhook unavailable",
            )

        provenance_urls = list(params.provenance_urls)
        if params.decision_id:
            decision = await ctx.store.get_decision(params.decision_id)
            if decision is None or decision.project_id != ctx.project_id:
                return ToolResult(ok=False, error="decision not found", summary="Workflow failed")
            for eid in decision.evidence_ids:
                if (
                    eid.startswith("doc_")
                    and (doc := await ctx.store.get_document(eid, project_id=ctx.project_id))
                    and doc.source_uri.startswith(("http://", "https://"))
                    and doc.source_uri not in provenance_urls
                ):
                    provenance_urls.append(doc.source_uri)

        payload: dict[str, Any] = {
            "event": params.event,
            "project_id": ctx.project_id,
            "decision_id": params.decision_id,
            "approval_id": ctx.approval_id,
            "summary": params.summary,
            "metrics": params.metrics,
            "provenance_urls": provenance_urls,
            "sent_at": utcnow().isoformat(),
        }
        body = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if secret:
            headers[SIGNATURE_HEADER] = sign_payload(body, secret)

        try:
            if ctx.settings.workflow_allow_private_hosts:
                async with httpx.AsyncClient(
                    timeout=ctx.settings.fetch_timeout_seconds,
                    transport=ctx.fetcher.transport,
                ) as client:
                    resp = await client.post(url, content=body, headers=headers)
                    status = resp.status_code
            else:
                await ctx.fetcher.validate(url)
                async with httpx.AsyncClient(
                    timeout=ctx.settings.fetch_timeout_seconds,
                    transport=ctx.fetcher.transport,
                    follow_redirects=False,
                ) as client:
                    resp = await client.post(url, content=body, headers=headers)
                    status = resp.status_code
        except EgressError as exc:
            return ToolResult(
                ok=False, error=f"blocked: {exc}", summary="Workflow blocked by egress policy"
            )
        except httpx.HTTPError as exc:
            return ToolResult(
                ok=False,
                error=redact_text(str(exc), 200),
                summary="Workflow webhook request failed",
            )

        ok = 200 <= status < 300
        return ToolResult(
            ok=ok,
            data={"status_code": status, "signed": bool(secret), "approval_id": ctx.approval_id},
            error=None if ok else f"HTTP {status}",
            summary=f"Workflow webhook responded HTTP {status}",
        )


PLUGINS = [TriggerWorkflowAction()]

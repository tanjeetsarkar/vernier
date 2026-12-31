"""Pillar 3: Core RPC client with JWT refresh/reissue and Claude Code Tool Alias Mapper."""

from __future__ import annotations

import base64
import json
import time
from typing import Any

import httpx

from vernier_contracts.principal import PRINCIPAL_HEADER, SERVICE_AUTH_HEADER
from vernier_contracts.rpc import (
    InternalActionRequest,
    InternalApprovalCreateRequest,
    InternalApprovalResponse,
    InternalAuditRequest,
    InternalLlmChatRequest,
    InternalLlmChatResponse,
    InternalToolRequest,
    InternalToolResponse,
    InternalToolSpec,
    InternalToolsResponse,
    ProjectIntelSnapshot,
    RunCommitRequest,
    RunCommitResponse,
    TokenRefreshResponse,
    TokenReissueRequest,
)

CLAUDE_CODE_TOOL_ALIASES: dict[str, str] = {
    "WebSearch": "web_search",
    "WebFetch": "web_fetch",
    "SQL": "duckdb_sql",
    "VernierQuery": "duckdb_sql",
}

SANDBOX_ONLY_TOOLS: frozenset[str] = frozenset({"Bash", "Read", "Write", "Edit", "Grep", "Glob"})


def map_tool_alias(raw_name: str) -> tuple[str, bool]:
    """Return `(resolved_name, is_sandbox_only)` for a tool call name."""
    if raw_name in SANDBOX_ONLY_TOOLS:
        return raw_name, True
    return CLAUDE_CODE_TOOL_ALIASES.get(raw_name, raw_name), False


def peek_jwt_claims(token: str) -> dict[str, Any]:
    """Decode JWT payload without signature verification (local scheduling/refresh peek only).

    Core ALWAYS re-verifies signature, issuer, audience, and expiry on every RPC call.
    """
    compact = token.strip()
    if compact.lower().startswith("bearer "):
        compact = compact[7:].strip()
    parts = compact.split(".")
    if len(parts) != 3:
        return {}
    try:
        padded = parts[1] + ("=" * (-len(parts[1]) % 4))
        decoded = json.loads(base64.urlsafe_b64decode(padded).decode("utf-8"))
        return decoded if isinstance(decoded, dict) else {}
    except Exception:
        return {}


class CoreRpcError(RuntimeError):
    """Raised when a Core `/internal/v1/*` RPC call returns an unexpected HTTP error."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(f"Core RPC {status_code}: {detail}")
        self.status_code = status_code
        self.detail = detail


class CoreRpcClient:
    """Async HTTP client talking exclusively to Core's `/internal/v1/*` gateway."""

    def __init__(
        self,
        *,
        base_url: str,
        principal_token: str,
        run_id: str,
        service_token: str | None = None,
        timeout_seconds: float = 45.0,
        refresh_window_seconds: int = 180,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = principal_token
        self.run_id = run_id
        self.service_token = (service_token or "").strip() or None
        self.refresh_window_seconds = refresh_window_seconds
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(
            base_url=self.base_url, timeout=timeout_seconds
        )

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    def _headers(self, *, include_principal: bool = True) -> dict[str, str]:
        hdrs: dict[str, str] = {}
        if include_principal:
            hdrs[PRINCIPAL_HEADER] = f"Bearer {self.token}"
        if self.service_token:
            hdrs[SERVICE_AUTH_HEADER] = self.service_token
        return hdrs

    async def ensure_fresh_token(self) -> None:
        """Proactively refresh near-expiry JWTs, or reissue expired ones via service auth."""
        claims = peek_jwt_claims(self.token)
        exp = claims.get("exp")
        if not isinstance(exp, int | float):
            return
        remaining = int(exp) - int(time.time())
        if remaining <= 0:
            await self.reissue_token()
        elif remaining < self.refresh_window_seconds:
            await self.refresh_token()

    async def refresh_token(self) -> str:
        resp = await self._client.post("/internal/v1/auth/refresh", headers=self._headers())
        if resp.status_code >= 400:
            raise CoreRpcError(resp.status_code, resp.text[:300])
        parsed = TokenRefreshResponse.model_validate(resp.json())
        self.token = parsed.token
        return parsed.token

    async def reissue_token(self) -> str:
        req = TokenReissueRequest(run_id=self.run_id, expired_token=self.token)
        resp = await self._client.post(
            "/internal/v1/auth/reissue",
            headers=self._headers(include_principal=False),
            json=req.model_dump(mode="json"),
        )
        if resp.status_code >= 400:
            raise CoreRpcError(resp.status_code, resp.text[:300])
        parsed = TokenRefreshResponse.model_validate(resp.json())
        self.token = parsed.token
        return parsed.token

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        timeout_seconds: float | None = None,
    ) -> httpx.Response:
        await self.ensure_fresh_token()
        req_kwargs: dict[str, Any] = {"headers": self._headers(), "json": json_body}
        if timeout_seconds is not None:
            req_kwargs["timeout"] = timeout_seconds
        resp = await self._client.request(method, path, **req_kwargs)
        if resp.status_code == 401 and self.service_token:
            # Handle clock skew or mid-flight expiry with exactly one reissue retry.
            await self.reissue_token()
            req_kwargs["headers"] = self._headers()
            resp = await self._client.request(method, path, **req_kwargs)
        if resp.status_code >= 400:
            raise CoreRpcError(resp.status_code, resp.text[:400])
        return resp

    async def list_tools(self) -> list[InternalToolSpec]:
        resp = await self._request("GET", "/internal/v1/tools")
        return InternalToolsResponse.model_validate(resp.json()).tools

    async def get_project_intel(self, project_id: str) -> ProjectIntelSnapshot:
        resp = await self._request("GET", f"/internal/v1/projects/{project_id}/intel")
        return ProjectIntelSnapshot.model_validate(resp.json())

    async def execute_tool(self, req: InternalToolRequest) -> InternalToolResponse:
        resp = await self._request(
            "POST", "/internal/v1/tools/execute", json_body=req.model_dump(mode="json")
        )
        return InternalToolResponse.model_validate(resp.json())

    async def execute_action(self, req: InternalActionRequest) -> InternalToolResponse:
        resp = await self._request(
            "POST", "/internal/v1/actions/execute", json_body=req.model_dump(mode="json")
        )
        return InternalToolResponse.model_validate(resp.json())

    async def create_approval(
        self, req: InternalApprovalCreateRequest
    ) -> InternalApprovalResponse:
        resp = await self._request(
            "POST", "/internal/v1/approvals", json_body=req.model_dump(mode="json")
        )
        return InternalApprovalResponse.model_validate(resp.json())

    async def get_approval(self, approval_id: str) -> InternalApprovalResponse:
        resp = await self._request("GET", f"/internal/v1/approvals/{approval_id}")
        return InternalApprovalResponse.model_validate(resp.json())

    async def commit_run(self, run_id: str, req: RunCommitRequest) -> RunCommitResponse:
        resp = await self._request(
            "POST",
            f"/internal/v1/runs/{run_id}/commit",
            json_body=req.model_dump(mode="json"),
            timeout_seconds=90.0,
        )
        return RunCommitResponse.model_validate(resp.json())

    async def append_audit(self, req: InternalAuditRequest) -> None:
        await self._request(
            "POST", "/internal/v1/audit/events", json_body=req.model_dump(mode="json")
        )

    async def fetch_plugin_bundle(self, plugin_id: str, bundle_sha256: str) -> bytes:
        resp = await self._request(
            "GET",
            f"/internal/v1/plugins/{plugin_id}/bundles/{bundle_sha256}",
            timeout_seconds=60.0,
        )
        return resp.content

    async def llm_chat(self, req: InternalLlmChatRequest) -> InternalLlmChatResponse:
        resp = await self._request(
            "POST",
            "/internal/v1/llm/chat",
            json_body=req.model_dump(mode="json"),
            timeout_seconds=float((req.timeout_seconds or 120.0) + 30.0),
        )
        return InternalLlmChatResponse.model_validate(resp.json())

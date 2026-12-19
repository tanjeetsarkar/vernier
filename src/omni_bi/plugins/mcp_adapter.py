"""Optional, read-only bridge that exposes allowlisted MCP server tools as native `Tool` plugins.

Disabled by default (`MCP_ENABLED=false`). When enabled, each server in `MCP_SERVERS_JSON` is
contacted over MCP's Streamable HTTP transport (JSON-RPC 2.0 via POST; JSON or SSE replies):
``initialize`` → ``notifications/initialized`` → ``tools/list``. Only tools that are

* named in that server's ``allowed_tools`` allowlist, and
* not annotated as destructive or non-read-only (`readOnlyHint=false` / `destructiveHint=true`)

are registered, as ``mcp_<server>_<tool>`` with registry origin ``"mcp"``. Calls are bounded by
the server's ``timeout_seconds`` and their text output is capped at ``max_output_chars``. The
activity timeline never shows MCP call arguments (the dispatcher reports "details omitted").
An unreachable server is logged and skipped so it can never block startup.
"""

from __future__ import annotations

import itertools
import json
import logging
import re
from typing import Any, ClassVar

import httpx
from pydantic import BaseModel, ConfigDict

from omni_bi.config import McpServerConfig, Settings
from omni_bi.models import ActivityDetail
from omni_bi.plugins.protocols import PluginContext, ToolBase, ToolResult
from omni_bi.plugins.registry import PluginRegistry, PluginRegistryError

log = logging.getLogger(__name__)

PROTOCOL_VERSION = "2025-03-26"
_NAME_RE = re.compile(r"[^a-z0-9_]+")


class McpError(RuntimeError):
    pass


class McpArgs(BaseModel):
    """Arguments are validated by the remote server; the advertised JSON Schema is shown to the LLM."""

    model_config = ConfigDict(extra="allow")


class McpClient:
    """Minimal MCP Streamable-HTTP client: one session, sequential JSON-RPC requests."""

    def __init__(self, server: McpServerConfig, transport: httpx.AsyncBaseTransport | None = None):
        self.server = server
        self._transport = transport
        self._ids = itertools.count(1)
        self._session_id: str | None = None

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=self._transport,
            timeout=self.server.timeout_seconds,
            follow_redirects=False,
        )

    def _headers(self) -> dict[str, str]:
        headers = {
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
            **self.server.headers,
        }
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id
        return headers

    async def _post(self, payload: dict[str, Any]) -> httpx.Response:
        async with self._client() as client:
            response = await client.post(self.server.url, json=payload, headers=self._headers())
        if response.status_code >= 400:
            raise McpError(f"{self.server.name}: HTTP {response.status_code}")
        self._session_id = response.headers.get("mcp-session-id", self._session_id)
        return response

    async def request(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        msg_id = next(self._ids)
        payload = {"jsonrpc": "2.0", "id": msg_id, "method": method, "params": params or {}}
        response = await self._post(payload)
        body = _parse_reply(response, msg_id)
        if "error" in body:
            err = body["error"] or {}
            raise McpError(f"{self.server.name}: {err.get('message', 'error')}")
        result = body.get("result")
        return result if isinstance(result, dict) else {}

    async def notify(self, method: str) -> None:
        await self._post({"jsonrpc": "2.0", "method": method})

    async def initialize(self) -> None:
        await self.request(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "omni-bi", "version": "0.1"},
            },
        )
        await self.notify("notifications/initialized")

    async def list_tools(self) -> list[dict[str, Any]]:
        return list((await self.request("tools/list")).get("tools", []))

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        return await self.request("tools/call", {"name": name, "arguments": arguments})


def _parse_reply(response: httpx.Response, msg_id: int) -> dict[str, Any]:
    if "text/event-stream" in response.headers.get("content-type", ""):
        for line in response.text.splitlines():
            if line.startswith("data:"):
                data = json.loads(line[5:].strip() or "{}")
                if isinstance(data, dict) and data.get("id") == msg_id:
                    return data
        raise McpError("no JSON-RPC reply in event stream")
    data = response.json()
    if not isinstance(data, dict):
        raise McpError("unexpected JSON-RPC reply")
    return data


def _is_read_only(tool: dict[str, Any]) -> bool:
    hints = tool.get("annotations") or {}
    return hints.get("readOnlyHint") is not False and hints.get("destructiveHint") is not True


class McpTool(ToolBase):
    """One remote MCP tool presented through the native `Tool` protocol."""

    InputSchema: ClassVar[type[BaseModel]] = McpArgs
    requires_approval: ClassVar[bool] = False
    activity_label: ClassVar[str] = "Querying an external MCP tool"

    def __init__(self, client: McpClient, remote: dict[str, Any]) -> None:
        server = client.server.name
        self.client = client
        self.remote_name = str(remote["name"])
        self.name = f"mcp_{server}_{_NAME_RE.sub('_', self.remote_name.lower())}"[:64]  # type: ignore[misc]
        desc = str(remote.get("description") or self.remote_name)
        self.description = f"[MCP {server}] {desc}"[:1000]  # type: ignore[misc]
        schema = remote.get("inputSchema")
        self.input_json_schema = (
            schema if isinstance(schema, dict) else {"type": "object", "properties": {}}
        )

    async def execute(self, ctx: PluginContext, params: Any) -> ToolResult:
        args = params.model_dump() if isinstance(params, BaseModel) else dict(params)
        try:
            result = await self.client.call_tool(self.remote_name, args)
        except (McpError, httpx.HTTPError, ValueError) as exc:
            return ToolResult(ok=False, error=f"MCP call failed: {exc}", summary="MCP call failed")
        cap = self.client.server.max_output_chars
        text = "\n".join(
            str(part.get("text", ""))
            for part in result.get("content", [])
            if isinstance(part, dict) and part.get("type") == "text"
        )
        truncated = len(text) > cap
        data = {"text": text[:cap], "truncated": truncated}
        if result.get("isError"):
            return ToolResult(ok=False, data=data, error="MCP tool reported an error")
        return ToolResult(
            ok=True,
            data=data,
            summary=f"{self.client.server.name} returned {min(len(text), cap)} characters"
            + (" (truncated)" if truncated else ""),
            details=[ActivityDetail(label="Server", value=self.client.server.name)],
        )


async def load_server_tools(
    server: McpServerConfig, transport: httpx.AsyncBaseTransport | None = None
) -> list[McpTool]:
    client = McpClient(server, transport)
    await client.initialize()
    allowed = set(server.allowed_tools)
    tools: list[McpTool] = []
    for remote in await client.list_tools():
        name = remote.get("name")
        if name not in allowed:
            continue
        if not _is_read_only(remote):
            log.warning("MCP %s: skipping %s (not read-only)", server.name, name)
            continue
        tools.append(McpTool(client, remote))
    return tools


async def register_mcp_tools(
    registry: PluginRegistry,
    settings: Settings,
    transport: httpx.AsyncBaseTransport | None = None,
) -> list[str]:
    """Register allowlisted read-only tools from every configured server; return their names."""
    names: list[str] = []
    for server in settings.mcp_servers:
        try:
            tools = await load_server_tools(server, transport)
        except (McpError, httpx.HTTPError, ValueError) as exc:
            log.warning("MCP server %s unavailable: %s", server.name, exc)
            continue
        for tool in tools:
            try:
                registry.register(tool, origin="mcp", category="tool")
            except PluginRegistryError as exc:
                log.warning("MCP %s: %s", server.name, exc)
                continue
            names.append(tool.name)
    return names

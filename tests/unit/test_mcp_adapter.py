"""MCP bridge: allowlist + read-only filtering, JSON/SSE replies, output caps, failure isolation."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx

from omni_bi.config import Settings
from omni_bi.plugins.mcp_adapter import McpArgs, register_mcp_tools
from omni_bi.plugins.protocols import PluginContext
from omni_bi.plugins.registry import PluginRegistry

REMOTE_TOOLS = [
    {
        "name": "lookup_ticket",
        "description": "Find a support ticket",
        "inputSchema": {"type": "object", "properties": {"q": {"type": "string"}}},
    },
    {"name": "delete_ticket", "annotations": {"destructiveHint": True}},
    {"name": "not_allowed", "description": "Not on the allowlist"},
]


def fake_server(
    sse: bool = False, text: str = "ticket #42: shipping delay"
) -> tuple[httpx.MockTransport, list[dict[str, Any]]]:
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append({"body": body, "session": request.headers.get("mcp-session-id")})
        if "id" not in body:
            return httpx.Response(202)
        result: dict[str, Any] = {
            "initialize": {"protocolVersion": "2025-03-26", "capabilities": {}},
            "tools/list": {"tools": REMOTE_TOOLS},
            "tools/call": {"content": [{"type": "text", "text": text}]},
        }[body["method"]]
        reply = {"jsonrpc": "2.0", "id": body["id"], "result": result}
        headers = {"mcp-session-id": "sess-1"}
        if sse:
            return httpx.Response(
                200,
                headers={**headers, "content-type": "text/event-stream"},
                text=f"event: message\ndata: {json.dumps(reply)}\n\n",
            )
        return httpx.Response(200, headers=headers, json=reply)

    return httpx.MockTransport(handler), seen


def mcp_settings(tmp_path: Path, max_chars: int = 8000) -> Settings:
    servers = [
        {
            "name": "helpdesk",
            "url": "http://mcp.local/mcp",
            "allowed_tools": ["lookup_ticket", "delete_ticket"],
            "max_output_chars": max_chars,
        }
    ]
    return Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        omni_data_dir=tmp_path,
        mcp_enabled=True,
        mcp_servers_json=json.dumps(servers),
    )


async def test_registers_only_allowlisted_read_only_tools(tmp_path: Path) -> None:
    transport, seen = fake_server()
    settings = mcp_settings(tmp_path)
    registry = PluginRegistry(settings)
    names = await register_mcp_tools(registry, settings, transport)
    assert names == ["mcp_helpdesk_lookup_ticket"]
    assert registry.origin_of("mcp_helpdesk_lookup_ticket") == "mcp"
    info = next(i for i in registry.describe() if i.name == "mcp_helpdesk_lookup_ticket")
    assert info.input_schema["properties"] == {"q": {"type": "string"}}
    assert seen[1]["body"]["method"] == "notifications/initialized"
    assert seen[2]["session"] == "sess-1"


async def test_call_returns_capped_text_over_sse(tmp_path: Path, services: Any) -> None:
    transport, seen = fake_server(sse=True, text="x" * 50)
    settings = mcp_settings(tmp_path, max_chars=10)
    registry = PluginRegistry(settings)
    await register_mcp_tools(registry, settings, transport)
    tool = registry.tools["mcp_helpdesk_lookup_ticket"]
    ctx: PluginContext = services.context("run_x")
    result = await tool.execute(ctx, McpArgs.model_validate({"q": "delay"}))
    assert result.ok
    assert result.data == {"text": "x" * 10, "truncated": True}
    assert seen[-1]["body"]["params"] == {"name": "lookup_ticket", "arguments": {"q": "delay"}}


async def test_unreachable_server_is_skipped(tmp_path: Path) -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    settings = mcp_settings(tmp_path)
    registry = PluginRegistry(settings)
    names = await register_mcp_tools(registry, settings, httpx.MockTransport(down))
    assert names == []
    assert not any(n.startswith("mcp_") for n in registry.callable_names())

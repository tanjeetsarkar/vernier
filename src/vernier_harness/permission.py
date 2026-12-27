"""Pillar 5: Zero-Trust PermissionGate evaluating ALLOW / ASK / DENY per tool call."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from vernier_contracts.principal import canonical_args_digest

GateDecision = Literal["ALLOW", "ASK", "DENY"]


@dataclass(frozen=True)
class PermissionResult:
    decision: GateDecision
    reason: str
    args_digest: str | None = None


class PermissionGate:
    """Evaluates capabilities, active skill `allowed-tools` intersection, and HITL policy."""

    def __init__(
        self,
        *,
        capabilities: list[str] | set[str],
        action_names: set[str],
        require_hitl_for_actions: bool = True,
        active_skill_allowed_tools: set[str] | None = None,
    ) -> None:
        self.capabilities = set(capabilities)
        self.action_names = set(action_names)
        self.require_hitl_for_actions = require_hitl_for_actions
        self.active_skill_allowed_tools = (
            set(active_skill_allowed_tools) if active_skill_allowed_tools is not None else None
        )

    def evaluate(self, tool_name: str, args: dict[str, Any]) -> PermissionResult:
        if "research:run" not in self.capabilities:
            return PermissionResult(
                decision="DENY",
                reason="missing required capability: research:run",
            )

        if (
            self.active_skill_allowed_tools is not None
            and tool_name not in self.active_skill_allowed_tools
        ):
            return PermissionResult(
                decision="DENY",
                reason=f"tool {tool_name!r} is outside active skill allowed-tools",
            )

        if tool_name == "memory_update":
            if not ({"research:run", "data:write"} & self.capabilities):
                return PermissionResult(
                    decision="DENY", reason="insufficient capability for memory_update"
                )
            return PermissionResult(decision="ALLOW", reason="bounded memory write permitted")

        if tool_name in self.action_names:
            digest = canonical_args_digest(args)
            if self.require_hitl_for_actions:
                return PermissionResult(
                    decision="ASK",
                    reason=f"action {tool_name!r} requires explicit HITL approval",
                    args_digest=digest,
                )
            return PermissionResult(
                decision="ASK",
                reason=f"action {tool_name!r} always requires approval on Core RPC",
                args_digest=digest,
            )

        return PermissionResult(decision="ALLOW", reason="permitted by capability policy")

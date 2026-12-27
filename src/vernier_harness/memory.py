"""Pillar 4: Hermes-style character-bounded persistent memory (`project` & `user` scopes)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from vernier_harness.pg_store import HarnessPgStore

MemoryScope = Literal["project", "user"]
MemoryOp = Literal["add", "replace", "remove"]

MEMORY_UPDATE_TOOL_SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "memory_update",
        "description": (
            "Update bounded persistent memory (project or user scope) for future runs. "
            "Enforces a strict character budget; compact or remove stale entries if full. "
            "Changes apply to subsequent runs (the active run's prompt snapshot stays frozen)."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "scope": {"type": "string", "enum": ["project", "user"]},
                "op": {"type": "string", "enum": ["add", "replace", "remove"]},
                "key_or_text": {"type": "string", "minLength": 1, "maxLength": 1000},
                "replacement": {"type": ["string", "null"], "maxLength": 1000},
            },
            "required": ["scope", "op", "key_or_text"],
            "additionalProperties": False,
        },
    },
}


class MemoryUpdateInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scope: MemoryScope
    op: MemoryOp
    key_or_text: str = Field(min_length=1, max_length=1_000)
    replacement: str | None = Field(default=None, max_length=1_000)


@dataclass(frozen=True)
class FrozenMemorySnapshot:
    project_content: str
    project_limit: int
    user_content: str
    user_limit: int

    def to_dict(self) -> dict[str, str]:
        return {
            "project_content": self.project_content,
            "project_limit": str(self.project_limit),
            "user_content": self.user_content,
            "user_limit": str(self.user_limit),
        }

    @classmethod
    def from_dict(cls, data: dict[str, str]) -> FrozenMemorySnapshot:
        return cls(
            project_content=data.get("project_content", ""),
            project_limit=int(data.get("project_limit", "2500")),
            user_content=data.get("user_content", ""),
            user_limit=int(data.get("user_limit", "1500")),
        )

    def render(self) -> str:
        p_used = len(self.project_content)
        u_used = len(self.user_content)
        parts = [
            f"PROJECT MEMORY [{p_used}/{self.project_limit} chars]:\n"
            + (self.project_content or "(empty)"),
            f"USER MEMORY [{u_used}/{self.user_limit} chars]:\n"
            + (self.user_content or "(empty)"),
        ]
        return "\n\n".join(parts)


class BoundedMemoryManager:
    """Enforces strict char caps + optimistic locking on `agent_memory`."""

    def __init__(
        self,
        store: HarnessPgStore,
        *,
        project_char_limit: int = 2_500,
        user_char_limit: int = 1_500,
    ) -> None:
        self.store = store
        self.project_char_limit = project_char_limit
        self.user_char_limit = user_char_limit

    def limit_for(self, scope: MemoryScope) -> int:
        return self.project_char_limit if scope == "project" else self.user_char_limit

    async def snapshot(self, project_id: str, user_id: str) -> FrozenMemorySnapshot:
        prj = await self.store.get_memory("project", project_id)
        usr = await self.store.get_memory("user", user_id)
        return FrozenMemorySnapshot(
            project_content=prj.content if prj else "",
            project_limit=self.project_char_limit,
            user_content=usr.content if usr else "",
            user_limit=self.user_char_limit,
        )

    async def apply_update(
        self,
        *,
        project_id: str,
        user_id: str,
        actor_id: str,
        params: MemoryUpdateInput,
    ) -> dict[str, Any]:
        owner_id = project_id if params.scope == "project" else user_id
        limit = self.limit_for(params.scope)

        for _attempt in range(3):
            existing = await self.store.get_memory(params.scope, owner_id)
            current = existing.content if existing else ""
            expected_version = existing.version if existing else 0
            entries = [line for line in current.splitlines() if line.strip()]
            needle = params.key_or_text.strip()

            if params.op == "add":
                if needle not in entries:
                    entries.append(needle)
            elif params.op == "remove":
                filtered = [line for line in entries if needle.lower() not in line.lower()]
                if len(filtered) == len(entries):
                    return {
                        "ok": False,
                        "error": f"memory entry matching {needle!r} not found in {params.scope} memory",
                    }
                entries = filtered
            elif params.op == "replace":
                if not params.replacement or not params.replacement.strip():
                    return {
                        "ok": False,
                        "error": "replace operation requires non-empty `replacement` text",
                    }
                rep = params.replacement.strip()
                replaced = False
                new_entries: list[str] = []
                for line in entries:
                    if not replaced and needle.lower() in line.lower():
                        new_entries.append(rep)
                        replaced = True
                    else:
                        new_entries.append(line)
                if not replaced:
                    return {
                        "ok": False,
                        "error": f"memory entry matching {needle!r} not found in {params.scope} memory",
                    }
                entries = new_entries

            candidate = "\n".join(entries)
            if len(candidate) > limit:
                return {
                    "ok": False,
                    "error": (
                        f"{params.scope} memory budget exceeded ({len(candidate)}/{limit} chars). "
                        "Remove or compact stale entries with op='remove' or op='replace' first."
                    ),
                    "chars_used": len(current),
                    "char_limit": limit,
                }

            saved = await self.store.upsert_memory_cas(
                scope=params.scope,
                owner_id=owner_id,
                content=candidate,
                char_limit=limit,
                expected_version=expected_version,
                updated_by=actor_id,
            )
            if saved is not None:
                return {
                    "ok": True,
                    "scope": params.scope,
                    "version": saved.version,
                    "chars_used": len(saved.content),
                    "char_limit": saved.char_limit,
                    "note": "Saved for future runs; active run prompt stays frozen.",
                }

        return {
            "ok": False,
            "error": "concurrent memory update conflict; please retry",
        }

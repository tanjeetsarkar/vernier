"""Zero-trust `PrincipalContext` JWT claims and canonical SHA-256 digest helper."""

from __future__ import annotations

import hashlib
import json
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

Role = Literal["viewer", "analyst", "approver", "admin"]

INTERNAL_JWT_ISSUER = "vernier-core"
INTERNAL_JWT_AUDIENCE = "vernier-internal"
PRINCIPAL_HEADER = "X-Vernier-Principal"
SERVICE_AUTH_HEADER = "X-Vernier-Service-Auth"


class PrincipalContext(BaseModel):
    """Verified identity, project scope, and capability claims passed from Core to Harness."""

    model_config = ConfigDict(extra="forbid")

    sub: str = Field(min_length=1)
    role: Role
    project_id: str = Field(min_length=1)
    capabilities: list[str] = Field(default_factory=list)
    run_id: str | None = None
    iss: str = INTERNAL_JWT_ISSUER
    aud: str = INTERNAL_JWT_AUDIENCE
    iat: int
    exp: int


def canonical_args_digest(args: dict[str, Any]) -> str:
    """Compute the deterministic SHA-256 digest binding an approval to exact tool arguments."""
    encoded = json.dumps(args, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()

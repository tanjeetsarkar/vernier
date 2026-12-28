"""Internal HS256 `X-Vernier-Principal` JWT signing, verification, and FastAPI dependency."""

from __future__ import annotations

import secrets
import time
from typing import Annotated

import jwt
from fastapi import Depends, HTTPException, Request
from pydantic import ValidationError

from omni_bi.config import Settings
from omni_bi.security.auth import AuthPrincipal
from omni_bi.security.rbac import capabilities_for_role
from vernier_contracts.principal import (
    INTERNAL_JWT_AUDIENCE,
    INTERNAL_JWT_ISSUER,
    PRINCIPAL_HEADER,
    SERVICE_AUTH_HEADER,
    PrincipalContext,
)

MIN_INTERNAL_SECRET_LEN = 32
_REQUIRED_CLAIMS = ("sub", "role", "project_id", "capabilities", "iss", "aud", "iat", "exp")


class InternalAuthConfigError(RuntimeError):
    """Raised when internal RPC auth is invoked without a valid `INTERNAL_JWT_SECRET`."""


class PrincipalTokenError(ValueError):
    """Raised when an `X-Vernier-Principal` JWT is missing, expired, malformed, or invalid."""


def _require_secret(settings: Settings) -> str:
    if settings.internal_jwt_secret is None:
        raise InternalAuthConfigError("INTERNAL_JWT_SECRET is not configured")
    secret = settings.internal_jwt_secret.get_secret_value().strip()
    if len(secret) < MIN_INTERNAL_SECRET_LEN:
        raise InternalAuthConfigError(
            f"INTERNAL_JWT_SECRET must be at least {MIN_INTERNAL_SECRET_LEN} characters"
        )
    return secret


def _strip_bearer(raw: str) -> str:
    value = raw.strip()
    if value.lower().startswith("bearer "):
        return value[7:].strip()
    return value


def sign_principal_token(
    principal: AuthPrincipal,
    settings: Settings,
    *,
    project_id: str,
    run_id: str | None = None,
    ttl_seconds: int | None = None,
    capabilities: list[str] | None = None,
) -> str:
    """Mint a short-lived HS256 JWT encoding verified caller identity and project scope."""
    secret = _require_secret(settings)
    now = int(time.time())
    ttl = ttl_seconds if ttl_seconds is not None else settings.internal_jwt_ttl_seconds
    if ttl <= 0:
        raise ValueError("ttl_seconds must be positive")
    ctx = PrincipalContext(
        sub=principal.subject,
        role=principal.role,
        project_id=project_id,
        capabilities=(
            list(capabilities)
            if capabilities is not None
            else capabilities_for_role(principal.role, settings)
        ),
        run_id=run_id,
        iss=INTERNAL_JWT_ISSUER,
        aud=INTERNAL_JWT_AUDIENCE,
        iat=now,
        exp=now + ttl,
    )
    return jwt.encode(ctx.model_dump(mode="json"), secret, algorithm="HS256")


def verify_principal_token(
    token: str,
    settings: Settings,
    *,
    leeway_seconds: int = 10,
) -> PrincipalContext:
    """Verify HS256 signature, issuer, audience, expiry, and strict `PrincipalContext` schema."""
    secret = _require_secret(settings)
    compact = _strip_bearer(token)
    if not compact:
        raise PrincipalTokenError("missing principal token")
    try:
        decoded = jwt.decode(
            compact,
            secret,
            algorithms=["HS256"],
            audience=INTERNAL_JWT_AUDIENCE,
            issuer=INTERNAL_JWT_ISSUER,
            leeway=leeway_seconds,
            options={"require": list(_REQUIRED_CLAIMS)},
        )
    except jwt.PyJWTError as exc:
        raise PrincipalTokenError(f"invalid principal token: {exc}") from exc
    if not isinstance(decoded, dict):
        raise PrincipalTokenError("invalid principal token payload")
    try:
        return PrincipalContext.model_validate(decoded)
    except ValidationError as exc:
        raise PrincipalTokenError(f"invalid principal claims: {exc}") from exc


def verify_principal_token_for_reissue(
    token: str,
    settings: Settings,
    *,
    max_age_seconds: int = 86_400,
) -> PrincipalContext:
    """Verify an expired token's HS256 signature, issuer, audience, and max reissue age.

    Must ONLY be called on endpoints authenticated by `require_service_auth()`.
    """
    secret = _require_secret(settings)
    compact = _strip_bearer(token)
    if not compact:
        raise PrincipalTokenError("missing expired principal token")
    try:
        decoded = jwt.decode(
            compact,
            secret,
            algorithms=["HS256"],
            audience=INTERNAL_JWT_AUDIENCE,
            issuer=INTERNAL_JWT_ISSUER,
            options={"verify_exp": False, "require": list(_REQUIRED_CLAIMS)},
        )
    except jwt.PyJWTError as exc:
        raise PrincipalTokenError(f"invalid expired principal token: {exc}") from exc
    if not isinstance(decoded, dict):
        raise PrincipalTokenError("invalid principal token payload")
    try:
        ctx = PrincipalContext.model_validate(decoded)
    except ValidationError as exc:
        raise PrincipalTokenError(f"invalid principal claims: {exc}") from exc
    now = int(time.time())
    if now - ctx.iat > max_age_seconds:
        raise PrincipalTokenError("principal token exceeded maximum reissue age")
    return ctx


def require_service_token_strict(request: Request) -> Settings:
    """Fail-closed dependency requiring `INTERNAL_SERVICE_TOKEN` and matching header."""
    services = getattr(request.app.state, "services", None)
    if services is None:
        raise HTTPException(status_code=503, detail="services unavailable")
    settings: Settings = services.settings
    if not settings.internal_rpc_enabled:
        raise HTTPException(status_code=503, detail="internal RPC is disabled")
    try:
        _require_secret(settings)
    except InternalAuthConfigError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    if settings.internal_service_token is None or not settings.internal_service_token.get_secret_value().strip():
        raise HTTPException(
            status_code=503,
            detail="INTERNAL_SERVICE_TOKEN is required for token reissue",
        )
    expected = settings.internal_service_token.get_secret_value().strip()
    supplied = (request.headers.get(SERVICE_AUTH_HEADER) or "").strip()
    if not supplied or not secrets.compare_digest(supplied, expected):
        raise HTTPException(status_code=401, detail="invalid or missing internal service token")
    return settings


def verify_service_token(header_value: str | None, settings: Settings) -> None:
    """Enforce optional `X-Vernier-Service-Auth` shared secret when configured."""
    if settings.internal_service_token is None:
        return
    expected = settings.internal_service_token.get_secret_value().strip()
    if not expected:
        return
    supplied = (header_value or "").strip()
    if not supplied or not secrets.compare_digest(supplied, expected):
        raise PrincipalTokenError("invalid or missing internal service token")


def require_principal_context(request: Request) -> PrincipalContext:
    """Fail-closed FastAPI dependency guarding every `/internal/v1/*` endpoint."""
    services = getattr(request.app.state, "services", None)
    if services is None:
        raise HTTPException(status_code=503, detail="services unavailable")
    settings: Settings = services.settings
    if not settings.internal_rpc_enabled:
        raise HTTPException(status_code=503, detail="internal RPC is disabled")
    try:
        _require_secret(settings)
    except InternalAuthConfigError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    try:
        verify_service_token(request.headers.get(SERVICE_AUTH_HEADER), settings)
        raw_header = request.headers.get(PRINCIPAL_HEADER)
        if not raw_header:
            raise PrincipalTokenError(f"missing {PRINCIPAL_HEADER} header")
        return verify_principal_token(raw_header, settings)
    except PrincipalTokenError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc


def require_capability(principal: PrincipalContext, capability: str) -> None:
    """Enforce that `capability` is present in the verified JWT's capability list."""
    if capability not in principal.capabilities:
        raise HTTPException(
            status_code=403,
            detail=f"missing required capability: {capability}",
        )


InternalPrincipalDep = Annotated[PrincipalContext, Depends(require_principal_context)]

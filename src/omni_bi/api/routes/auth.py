"""Auth routes (`/v1/auth/*`), project RBAC memberships, and encrypted admin secret overrides."""

from __future__ import annotations

from typing import Annotated
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field

from omni_bi.api.deps import ServicesDep
from omni_bi.models import utcnow
from omni_bi.security.audit import record_audit_event
from omni_bi.security.auth import (
    OIDC_STATE_COOKIE,
    SESSION_COOKIE,
    SESSION_TTL_SECONDS,
    AuthPrincipal,
    Role,
    create_session_token,
    fetch_oidc_discovery,
    get_current_principal,
    map_groups_to_role,
    pkce_pair,
    sign_cookie_payload,
    verify_cookie_payload,
    verify_oidc_id_token,
    verify_password,
)
from omni_bi.security.rbac import capabilities_for_role, require_role, resolve_effective_role
from omni_bi.security.secrets import SecretsCipher, SecretsError

public_router = APIRouter(tags=["auth"])
router = APIRouter(tags=["auth"])


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    username: str = Field(min_length=1, max_length=120)
    password: str = Field(min_length=1, max_length=512)


class MembershipInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    subject: str = Field(min_length=1, max_length=200)
    role: Role


class SecretWriteInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    value: str = Field(min_length=1, max_length=8192)
    scope: str = Field(default="global", min_length=1, max_length=80)


def _principal_json(
    principal: AuthPrincipal,
    mode: str,
    *,
    settings: object | None = None,
    effective_role: Role | None = None,
) -> dict[str, object]:
    active_role = effective_role or principal.role
    return {
        "user_id": principal.subject,
        "subject": principal.subject,
        "email": principal.email,
        "role": active_role,
        "groups": list(principal.groups),
        "auth_mode": mode,
        "capabilities": capabilities_for_role(active_role, settings),  # type: ignore[arg-type]
    }


@public_router.post("/auth/login")
async def login(body: LoginRequest, request: Request, response: Response) -> dict[str, object]:
    """Authenticate under `OMNI_BI_AUTH_MODE=local` against `local_users` or bootstrap admin."""
    services = request.app.state.services
    settings = services.settings
    if settings.omni_bi_auth_mode != "local":
        raise HTTPException(400, f"password login is disabled in {settings.omni_bi_auth_mode} mode")

    local_user = await services.store.get_local_user_by_email(body.username)
    if local_user is not None:
        if local_user["disabled"] or not verify_password(body.password, local_user["password_hash"]):
            await record_audit_event(
                services.store,
                action="auth.failed",
                actor_id=body.username.strip().lower(),
                actor_role=str(local_user["role"]),
                target_type="auth",
                outcome="denied",
                details={"reason": "invalid_credentials", "source": "local_users"},
            )
            raise HTTPException(401, "invalid username or password")
        role_val: Role = (
            local_user["role"]
            if local_user["role"] in {"viewer", "analyst", "approver", "admin"}
            else "viewer"
        )
        principal = AuthPrincipal(
            subject=str(local_user["user_id"]),
            email=str(local_user["email"]),
            role=role_val,
            auth_mode="local",
        )
    else:
        pw_hash = (
            settings.omni_admin_password_hash.get_secret_value().strip()
            if settings.omni_admin_password_hash
            else ""
        )
        if not pw_hash:
            await record_audit_event(
                services.store,
                action="auth.failed",
                actor_id=body.username,
                actor_role="anonymous",
                target_type="auth",
                outcome="denied",
                details={"reason": "password_not_configured"},
            )
            raise HTTPException(400, "OMNI_ADMIN_PASSWORD_HASH is not configured")
        if body.username != settings.omni_admin_username or not verify_password(
            body.password, pw_hash
        ):
            await record_audit_event(
                services.store,
                action="auth.failed",
                actor_id=body.username,
                actor_role="anonymous",
                target_type="auth",
                outcome="denied",
                details={"reason": "invalid_credentials", "source": "env_admin"},
            )
            raise HTTPException(401, "invalid username or password")
        principal = AuthPrincipal(subject=body.username, role="admin", auth_mode="local")

    token = create_session_token(principal, settings)
    response.set_cookie(
        key=SESSION_COOKIE,
        value=token,
        max_age=SESSION_TTL_SECONDS,
        httponly=True,
        samesite="lax",
        secure=request.url.scheme == "https",
    )
    await record_audit_event(
        services.store,
        action="auth.login",
        actor_id=principal.subject,
        actor_role=principal.role,
        target_type="auth",
        outcome="ok",
        details={"auth_mode": "local"},
    )
    return _principal_json(principal, "local", settings=settings)


@public_router.post("/auth/logout")
async def logout(response: Response) -> dict[str, str]:
    response.delete_cookie(SESSION_COOKIE)
    response.delete_cookie(OIDC_STATE_COOKIE)
    return {"status": "logged_out"}


@public_router.get("/auth/oidc/login")
async def oidc_login(request: Request) -> RedirectResponse:
    """Start Authorization Code + PKCE (`S256`) login against the configured OIDC issuer."""
    settings = request.app.state.services.settings
    if settings.omni_bi_auth_mode != "oidc":
        raise HTTPException(400, "OIDC login requires OMNI_BI_AUTH_MODE=oidc")
    if not (settings.omni_oidc_issuer and settings.omni_oidc_client_id and settings.omni_oidc_redirect_uri):
        raise HTTPException(503, "OIDC issuer, client_id, and redirect_uri must be configured")
    transport = request.app.state.services.extras.get("oidc_transport")
    discovery = await fetch_oidc_discovery(settings.omni_oidc_issuer, transport=transport)
    auth_endpoint = str(discovery["authorization_endpoint"])
    verifier, challenge = pkce_pair()
    state_cookie = sign_cookie_payload({"verifier": verifier, "state": verifier[:16]}, settings)
    params = {
        "response_type": "code",
        "client_id": settings.omni_oidc_client_id,
        "redirect_uri": settings.omni_oidc_redirect_uri,
        "scope": "openid email profile groups",
        "state": verifier[:16],
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    redirect = RedirectResponse(url=f"{auth_endpoint}?{urlencode(params)}", status_code=302)
    redirect.set_cookie(
        key=OIDC_STATE_COOKIE,
        value=state_cookie,
        max_age=300,
        httponly=True,
        samesite="lax",
        secure=request.url.scheme == "https",
    )
    return redirect


@public_router.get("/auth/oidc/callback")
async def oidc_callback(code: str, state: str, request: Request) -> JSONResponse:
    """Verify state/PKCE, exchange authorization code, verify JWKS ID token, and set session cookie."""
    settings = request.app.state.services.settings
    if settings.omni_bi_auth_mode != "oidc":
        raise HTTPException(400, "OIDC callback requires OMNI_BI_AUTH_MODE=oidc")
    if not (
        settings.omni_oidc_issuer
        and settings.omni_oidc_client_id
        and settings.omni_oidc_redirect_uri
    ):
        raise HTTPException(503, "OIDC configuration incomplete")
    raw_cookie = request.cookies.get(OIDC_STATE_COOKIE)
    stored = verify_cookie_payload(raw_cookie, settings) if raw_cookie else None
    services = request.app.state.services
    if not stored or stored.get("state") != state:
        await record_audit_event(
            services.store,
            action="auth.failed",
            actor_id="oidc",
            actor_role="anonymous",
            target_type="auth",
            outcome="denied",
            details={"reason": "invalid_oidc_state"},
        )
        raise HTTPException(400, "invalid or expired OIDC state")

    transport = services.extras.get("oidc_transport")
    discovery = await fetch_oidc_discovery(settings.omni_oidc_issuer, transport=transport)
    token_data: dict[str, str] = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": settings.omni_oidc_redirect_uri,
        "client_id": settings.omni_oidc_client_id,
        "code_verifier": str(stored["verifier"]),
    }
    if settings.omni_oidc_client_secret is not None:
        token_data["client_secret"] = settings.omni_oidc_client_secret.get_secret_value()
    async with httpx.AsyncClient(timeout=10.0, transport=transport) as client:
        token_resp = await client.post(str(discovery["token_endpoint"]), data=token_data)
        if token_resp.status_code >= 400:
            await record_audit_event(
                services.store,
                action="auth.failed",
                actor_id="oidc",
                actor_role="anonymous",
                target_type="auth",
                outcome="denied",
                details={"reason": "token_exchange_failed"},
            )
            raise HTTPException(401, "OIDC token exchange failed")
        tokens = token_resp.json()
    id_token = tokens.get("id_token")
    if not isinstance(id_token, str):
        raise HTTPException(401, "OIDC response missing id_token")
    try:
        claims = await verify_oidc_id_token(
            id_token,
            issuer=settings.omni_oidc_issuer,
            client_id=settings.omni_oidc_client_id,
            jwks_uri=str(discovery["jwks_uri"]),
            transport=transport,
        )
    except Exception as exc:
        await record_audit_event(
            services.store,
            action="auth.failed",
            actor_id="oidc",
            actor_role="anonymous",
            target_type="auth",
            outcome="denied",
            details={"reason": "invalid_id_token"},
        )
        raise HTTPException(401, f"invalid OIDC id_token: {exc}") from exc

    groups_raw = claims.get("groups") or []
    groups = tuple(str(g) for g in groups_raw) if isinstance(groups_raw, list) else ()
    principal = AuthPrincipal(
        subject=str(claims.get("sub") or claims.get("email") or "oidc-user"),
        email=str(claims["email"]) if claims.get("email") else None,
        role=map_groups_to_role(groups, settings),
        groups=groups,
        auth_mode="oidc",
    )
    session = create_session_token(principal, settings)
    await record_audit_event(
        services.store,
        action="auth.login",
        actor_id=principal.subject,
        actor_role=principal.role,
        target_type="auth",
        outcome="ok",
        details={"auth_mode": "oidc"},
    )
    resp = JSONResponse(_principal_json(principal, "oidc", settings=settings))
    resp.delete_cookie(OIDC_STATE_COOKIE)
    resp.set_cookie(
        key=SESSION_COOKIE,
        value=session,
        max_age=SESSION_TTL_SECONDS,
        httponly=True,
        samesite="lax",
        secure=request.url.scheme == "https",
    )
    return resp


@router.get("/auth/me")
async def whoami(
    request: Request,
    principal: Annotated[AuthPrincipal, Depends(get_current_principal)],
) -> dict[str, object]:
    settings = request.app.state.services.settings
    effective_role = await resolve_effective_role(request, principal)
    return _principal_json(
        principal,
        settings.omni_bi_auth_mode,
        settings=settings,
        effective_role=effective_role,
    )


@router.get(
    "/projects/{project_id}/memberships",
    dependencies=[Depends(require_role("admin"))],
)
async def list_memberships(project_id: str, services: ServicesDep) -> list[dict[str, str]]:
    await services.require_project(project_id)
    return await services.store.list_project_memberships(project_id)


@router.put("/projects/{project_id}/memberships")
async def upsert_membership(
    project_id: str,
    body: MembershipInput,
    services: ServicesDep,
    principal: Annotated[AuthPrincipal, Depends(require_role("admin"))],
) -> dict[str, str]:
    await services.require_project(project_id)
    await services.store.set_project_membership(project_id, body.subject, body.role, utcnow())
    await record_audit_event(
        services.store,
        action="user.role_changed",
        actor_id=principal.subject,
        actor_role=principal.role,
        target_type="membership",
        target_id=body.subject,
        project_id=project_id,
        details={"role": body.role},
    )
    return {"project_id": project_id, "subject": body.subject, "role": body.role}


@router.delete(
    "/projects/{project_id}/memberships/{subject}",
    status_code=204,
)
async def remove_membership(
    project_id: str,
    subject: str,
    services: ServicesDep,
    principal: Annotated[AuthPrincipal, Depends(require_role("admin"))],
) -> None:
    deleted = await services.store.delete_project_membership(project_id, subject)
    if not deleted:
        raise HTTPException(404, "membership not found")
    await record_audit_event(
        services.store,
        action="user.role_changed",
        actor_id=principal.subject,
        actor_role=principal.role,
        target_type="membership",
        target_id=subject,
        project_id=project_id,
        details={"removed": True},
    )


@router.get("/admin/secrets", dependencies=[Depends(require_role("admin"))])
async def list_secrets(services: ServicesDep, scope: str = "global") -> list[dict[str, str]]:
    return await services.store.list_encrypted_secret_keys(scope)


@router.put("/admin/secrets/{key}")
async def put_secret(
    key: str,
    body: SecretWriteInput,
    services: ServicesDep,
    principal: Annotated[AuthPrincipal, Depends(require_role("admin"))],
) -> dict[str, str]:
    try:
        cipher = SecretsCipher(services.settings.omni_bi_master_key)
        ciphertext = cipher.encrypt_text(body.value)
    except SecretsError as exc:
        raise HTTPException(503, str(exc)) from exc
    now = utcnow()
    await services.store.put_encrypted_secret(body.scope, key, ciphertext, now)
    await record_audit_event(
        services.store,
        action="secret.rotated",
        actor_id=principal.subject,
        actor_role=principal.role,
        target_type="secret",
        target_id=key,
        details={"scope": body.scope, "op": "put"},
    )
    return {"scope": body.scope, "key": key, "updated_at": now.isoformat(), "encrypted": "true"}


@router.delete(
    "/admin/secrets/{key}",
    status_code=204,
)
async def delete_secret(
    key: str,
    services: ServicesDep,
    principal: Annotated[AuthPrincipal, Depends(require_role("admin"))],
    scope: str = "global",
) -> None:
    deleted = await services.store.delete_encrypted_secret(scope, key)
    if not deleted:
        raise HTTPException(404, "secret not found")
    await record_audit_event(
        services.store,
        action="secret.rotated",
        actor_id=principal.subject,
        actor_role=principal.role,
        target_type="secret",
        target_id=key,
        details={"scope": scope, "op": "delete"},
    )

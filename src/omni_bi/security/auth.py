"""Self-hosted authentication modes (`local`, `forward_auth`, `oidc`) and signed session cookies."""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import json
import secrets
import time
from dataclasses import dataclass
from typing import Any, Literal

import httpx
import jwt
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from fastapi import HTTPException, Request

from omni_bi.config import Settings

Role = Literal["viewer", "analyst", "approver", "admin"]
SESSION_COOKIE = "vernier_session"
OIDC_STATE_COOKIE = "vernier_oidc_state"
SESSION_TTL_SECONDS = 86_400 * 7
_hasher = PasswordHasher()


@dataclass(frozen=True)
class AuthPrincipal:
    subject: str
    role: Role
    email: str | None = None
    groups: tuple[str, ...] = ()
    auth_mode: str = "local"


def hash_password(password: str) -> str:
    """Create an Argon2id password hash suitable for `OMNI_ADMIN_PASSWORD_HASH`."""
    return _hasher.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return bool(_hasher.verify(password_hash, password))
    except VerifyMismatchError:
        return False
    except Exception:
        return False


def _session_key(settings: Settings) -> bytes:
    if settings.omni_session_secret is not None:
        raw = settings.omni_session_secret.get_secret_value().strip()
        if raw:
            return hashlib.sha256(raw.encode("utf-8")).digest()
    if settings.omni_bi_master_key is not None:
        raw = settings.omni_bi_master_key.get_secret_value().strip()
        if raw:
            return hashlib.sha256(b"vernier-session:" + raw.encode("utf-8")).digest()
    if settings.omni_api_key:
        return hashlib.sha256(b"vernier-session:" + settings.omni_api_key.encode("utf-8")).digest()
    return hashlib.sha256(b"vernier-ephemeral-dev-session").digest()


def _b64u_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64u_decode(token: str) -> bytes:
    padding = "=" * (-len(token) % 4)
    return base64.urlsafe_b64decode(token + padding)


def sign_cookie_payload(payload: dict[str, Any], settings: Settings) -> str:
    raw = _b64u_encode(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8"))
    sig = hmac.new(_session_key(settings), raw.encode("ascii"), hashlib.sha256).digest()
    return f"{raw}.{_b64u_encode(sig)}"


def verify_cookie_payload(token: str, settings: Settings) -> dict[str, Any] | None:
    if "." not in token:
        return None
    raw, sig = token.split(".", 1)
    expected = _b64u_encode(
        hmac.new(_session_key(settings), raw.encode("ascii"), hashlib.sha256).digest()
    )
    if not secrets.compare_digest(sig, expected):
        return None
    try:
        data = json.loads(_b64u_decode(raw).decode("utf-8"))
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    exp = data.get("exp")
    if isinstance(exp, int | float) and time.time() > exp:
        return None
    return data


def create_session_token(principal: AuthPrincipal, settings: Settings, ttl: int = SESSION_TTL_SECONDS) -> str:
    return sign_cookie_payload(
        {
            "sub": principal.subject,
            "email": principal.email,
            "role": principal.role,
            "groups": list(principal.groups),
            "mode": principal.auth_mode,
            "exp": int(time.time()) + ttl,
        },
        settings,
    )


def _split_csv(value: str) -> set[str]:
    return {item.strip().lower() for item in value.split(",") if item.strip()}


def map_groups_to_role(groups: list[str] | tuple[str, ...], settings: Settings) -> Role:
    lowered = {g.strip().lower() for g in groups if g.strip()}
    admin_groups = _split_csv(settings.omni_oidc_admin_groups) or {"admin", "admins", "vernier-admin"}
    approver_groups = _split_csv(settings.omni_oidc_approver_groups) or {"approver", "approvers", "vernier-approver"}
    analyst_groups = _split_csv(settings.omni_oidc_analyst_groups) or {"analyst", "analysts", "vernier-analyst"}
    if lowered & admin_groups:
        return "admin"
    if lowered & approver_groups:
        return "approver"
    if lowered & analyst_groups:
        return "analyst"
    return "viewer"


def _trusted_proxy(request: Request, settings: Settings) -> bool:
    configured = settings.omni_trusted_proxy_ips.strip()
    if not configured:
        return True
    client_host = request.client.host if request.client else ""
    try:
        client_ip = ipaddress.ip_address(client_host)
    except ValueError:
        return False
    for raw in configured.split(","):
        entry = raw.strip()
        if not entry:
            continue
        try:
            if "/" in entry:
                if client_ip in ipaddress.ip_network(entry, strict=False):
                    return True
            elif client_ip == ipaddress.ip_address(entry):
                return True
        except ValueError:
            continue
    return False


def _valid_api_key(request: Request, settings: Settings) -> bool:
    expected = settings.omni_api_key
    if not expected:
        return False
    supplied = request.headers.get("x-api-key") or request.query_params.get("api_key") or ""
    return bool(supplied) and secrets.compare_digest(supplied, expected)


def _session_principal(request: Request, settings: Settings) -> AuthPrincipal | None:
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        return None
    data = verify_cookie_payload(token, settings)
    if data is None or not isinstance(data.get("sub"), str):
        return None
    role_raw = data.get("role", "viewer")
    role: Role = role_raw if role_raw in {"viewer", "analyst", "approver", "admin"} else "viewer"
    groups = tuple(str(g) for g in data.get("groups", []))
    return AuthPrincipal(
        subject=data["sub"],
        email=str(data["email"]) if data.get("email") else None,
        role=role,
        groups=groups,
        auth_mode=str(data.get("mode", settings.omni_bi_auth_mode)),
    )


def get_current_principal(request: Request) -> AuthPrincipal:
    """Resolve the active caller under `OMNI_BI_AUTH_MODE` (`local`, `forward_auth`, `oidc`)."""
    settings: Settings = request.app.state.services.settings
    mode = settings.omni_bi_auth_mode

    # Static OMNI_API_KEY check always applies when set (programmatic / CI clients).
    api_key_ok = _valid_api_key(request, settings)
    if settings.omni_api_key and api_key_ok:
        return AuthPrincipal(subject="api-key", role="admin", auth_mode="api_key")

    if mode == "local":
        session = _session_principal(request, settings)
        if session is not None:
            return session
        password_configured = bool(
            settings.omni_admin_password_hash
            and settings.omni_admin_password_hash.get_secret_value().strip()
        )
        if password_configured or settings.omni_auth_required:
            raise HTTPException(status_code=401, detail="authentication required")
        if settings.omni_api_key:
            raise HTTPException(status_code=401, detail="invalid or missing API key")
        return AuthPrincipal(subject=settings.omni_admin_username, role="admin", auth_mode="local")

    if mode == "forward_auth":
        if not _trusted_proxy(request, settings):
            raise HTTPException(status_code=403, detail="untrusted proxy for forward_auth")
        remote_user = (request.headers.get("remote-user") or "").strip()
        if not remote_user:
            raise HTTPException(status_code=401, detail="missing Remote-User header")
        remote_email = (request.headers.get("remote-email") or "").strip() or None
        raw_groups = request.headers.get("remote-groups") or ""
        groups = tuple(g.strip() for g in raw_groups.replace(";", ",").split(",") if g.strip())
        role = map_groups_to_role(groups, settings)
        return AuthPrincipal(
            subject=remote_user,
            email=remote_email,
            role=role,
            groups=groups,
            auth_mode="forward_auth",
        )

    # mode == "oidc"
    session = _session_principal(request, settings)
    if session is not None:
        return session
    raise HTTPException(status_code=401, detail="OIDC sign-in required")


def pkce_pair() -> tuple[str, str]:
    verifier = _b64u_encode(secrets.token_bytes(32))
    challenge = _b64u_encode(hashlib.sha256(verifier.encode("ascii")).digest())
    return verifier, challenge


async def fetch_oidc_discovery(
    issuer: str, *, transport: httpx.AsyncBaseTransport | None = None
) -> dict[str, Any]:
    url = f"{issuer.rstrip('/')}/.well-known/openid-configuration"
    async with httpx.AsyncClient(timeout=10.0, transport=transport) as client:
        resp = await client.get(url)
        resp.raise_for_status()
        data = resp.json()
    if not isinstance(data, dict):
        raise ValueError("invalid OIDC discovery response")
    return data


async def verify_oidc_id_token(
    id_token: str,
    *,
    issuer: str,
    client_id: str,
    jwks_uri: str,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    """Verify an OIDC ID token signature and standard claims against the IdP's JWKS."""
    async with httpx.AsyncClient(timeout=10.0, transport=transport) as client:
        resp = await client.get(jwks_uri)
        resp.raise_for_status()
        jwks = resp.json()
    header = jwt.get_unverified_header(id_token)
    kid = header.get("kid")
    keys = jwks.get("keys", []) if isinstance(jwks, dict) else []
    selected = next((k for k in keys if not kid or k.get("kid") == kid), None)
    if selected is None:
        raise jwt.InvalidTokenError("no matching JWKS key found")
    public_key = jwt.PyJWK.from_dict(selected).key
    alg = str(header.get("alg") or "RS256")
    claims = jwt.decode(
        id_token,
        public_key,
        algorithms=[alg],
        audience=client_id,
        issuer=issuer.rstrip("/"),
    )
    return dict(claims)

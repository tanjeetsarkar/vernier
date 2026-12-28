"""Unit & HTTP tests for `vernier_contracts` isolation and `X-Vernier-Principal` JWT security."""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

import httpx
import jwt
import pytest
from pydantic import SecretStr

from omni_bi.api.app import create_app
from omni_bi.config import Settings
from omni_bi.harness.llm import MockLLMClient
from omni_bi.security.auth import AuthPrincipal
from omni_bi.security.principal_jwt import (
    InternalAuthConfigError,
    PrincipalTokenError,
    sign_principal_token,
    verify_principal_token,
)
from omni_bi.services import build_services
from tests.conftest import TEST_DIM
from vernier_contracts.principal import (
    INTERNAL_JWT_AUDIENCE,
    INTERNAL_JWT_ISSUER,
    PRINCIPAL_HEADER,
    SERVICE_AUTH_HEADER,
)

TEST_SECRET = "s" * 40


def _make_settings(tmp_path: Path, **overrides: object) -> Settings:
    return Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        omni_data_dir=tmp_path / "data",
        store_backend="sqlite",
        blob_backend="local",
        bus_backend="memory",
        llm_provider="mock",
        embedding_dim=TEST_DIM,
        **overrides,  # type: ignore[arg-type]
    )


def test_vernier_contracts_has_zero_core_dependencies() -> None:
    code = (
        "import sys, vernier_contracts; "
        "banned = [m for m in ('omni_bi', 'duckdb', 'pandera') if m in sys.modules]; "
        "assert not banned, f'unexpected imports: {banned}'"
    )
    res = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
    assert res.returncode == 0, res.stderr


def test_sign_and_verify_principal_roundtrip(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path, internal_jwt_secret=SecretStr(TEST_SECRET))
    token = sign_principal_token(
        AuthPrincipal(subject="alice", role="analyst"),
        settings,
        project_id="prj_default",
        run_id="run_123",
    )
    ctx_raw = verify_principal_token(token, settings)
    ctx_bearer = verify_principal_token(f"Bearer {token}", settings)
    assert ctx_raw == ctx_bearer
    assert ctx_raw.sub == "alice"
    assert ctx_raw.role == "analyst"
    assert ctx_raw.project_id == "prj_default"
    assert ctx_raw.run_id == "run_123"
    assert "research:run" in ctx_raw.capabilities
    assert ctx_raw.exp - ctx_raw.iat == 900


def test_missing_or_short_secret_fails_closed(tmp_path: Path) -> None:
    no_secret = _make_settings(tmp_path, internal_jwt_secret=None)
    short_secret = _make_settings(tmp_path, internal_jwt_secret=SecretStr("too-short"))
    with pytest.raises(InternalAuthConfigError):
        sign_principal_token(
            AuthPrincipal(subject="a", role="admin"), no_secret, project_id="prj_default"
        )
    with pytest.raises(InternalAuthConfigError):
        verify_principal_token("anything", short_secret)


@pytest.mark.parametrize("bad_case", ["expired", "wrong_iss", "wrong_aud", "wrong_secret", "alg_none"])
def test_verify_rejects_invalid_tokens(tmp_path: Path, bad_case: str) -> None:
    settings = _make_settings(tmp_path, internal_jwt_secret=SecretStr(TEST_SECRET))
    now = int(time.time())
    payload = {
        "sub": "alice",
        "role": "analyst",
        "project_id": "prj_default",
        "capabilities": ["intelligence:read", "research:run"],
        "iss": INTERNAL_JWT_ISSUER,
        "aud": INTERNAL_JWT_AUDIENCE,
        "iat": now,
        "exp": now + 300,
    }
    secret = TEST_SECRET
    alg = "HS256"
    if bad_case == "expired":
        payload["iat"] = now - 600
        payload["exp"] = now - 120
    elif bad_case == "wrong_iss":
        payload["iss"] = "attacker"
    elif bad_case == "wrong_aud":
        payload["aud"] = "other-service"
    elif bad_case == "wrong_secret":
        secret = "x" * 40
    elif bad_case == "alg_none":
        token = jwt.encode(payload, "", algorithm="none")
        with pytest.raises(PrincipalTokenError):
            verify_principal_token(token, settings)
        return

    token = jwt.encode(payload, secret, algorithm=alg)
    with pytest.raises(PrincipalTokenError):
        verify_principal_token(token, settings)


async def test_http_fail_closed_service_auth_rbac_and_refresh(tmp_path: Path) -> None:
    # Unset secret -> 503 fail-closed
    unconfigured = _make_settings(tmp_path / "unset", internal_jwt_secret=None)
    svc_unset = await build_services(unconfigured, llm=MockLLMClient())
    app_unset = create_app(unconfigured, services=svc_unset)
    try:
        app_unset.state.services = svc_unset
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app_unset), base_url="http://testserver"
        ) as client:
            resp = await client.post("/internal/v1/tools/execute", json={"tool_name": "list_sources"})
            assert resp.status_code == 503
    finally:
        await svc_unset.close()

    # Disabled flag -> 503
    disabled = _make_settings(
        tmp_path / "disabled",
        internal_jwt_secret=SecretStr(TEST_SECRET),
        internal_rpc_enabled=False,
    )
    svc_dis = await build_services(disabled, llm=MockLLMClient())
    app_dis = create_app(disabled, services=svc_dis)
    try:
        app_dis.state.services = svc_dis
        token = sign_principal_token(
            AuthPrincipal(subject="bob", role="analyst"), disabled, project_id="prj_default"
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app_dis), base_url="http://testserver"
        ) as client:
            resp = await client.get(
                "/internal/v1/projects/prj_default/intel",
                headers={PRINCIPAL_HEADER: f"Bearer {token}"},
            )
            assert resp.status_code == 503
    finally:
        await svc_dis.close()

    # Configured with optional service auth token
    settings = _make_settings(
        tmp_path / "cfg",
        internal_jwt_secret=SecretStr(TEST_SECRET),
        internal_service_token=SecretStr("svc-secret-123"),
    )
    svc = await build_services(settings, llm=MockLLMClient())
    app = create_app(settings, services=svc)
    try:
        app.state.services = svc
        other_prj = await svc.store.create_project("Other")
        viewer_tok = sign_principal_token(
            AuthPrincipal(subject="v", role="viewer"), settings, project_id="prj_default"
        )
        analyst_tok = sign_principal_token(
            AuthPrincipal(subject="a", role="analyst"),
            settings,
            project_id="prj_default",
            run_id=None,
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            # Missing / wrong service token -> 401
            r = await client.get(
                "/internal/v1/projects/prj_default/intel",
                headers={PRINCIPAL_HEADER: f"Bearer {analyst_tok}"},
            )
            assert r.status_code == 401
            r = await client.get(
                "/internal/v1/projects/prj_default/intel",
                headers={
                    PRINCIPAL_HEADER: f"Bearer {analyst_tok}",
                    SERVICE_AUTH_HEADER: "wrong",
                },
            )
            assert r.status_code == 401

            # Tampered JWT payload -> 401
            parts = analyst_tok.split(".")
            tampered = f"{parts[0]}.{parts[1][:-2]}aa.{parts[2]}"
            r = await client.get(
                "/internal/v1/projects/prj_default/intel",
                headers={
                    PRINCIPAL_HEADER: f"Bearer {tampered}",
                    SERVICE_AUTH_HEADER: "svc-secret-123",
                },
            )
            assert r.status_code == 401

            # Viewer cannot call /tools/execute -> 403
            r = await client.post(
                "/internal/v1/tools/execute",
                headers={
                    PRINCIPAL_HEADER: f"Bearer {viewer_tok}",
                    SERVICE_AUTH_HEADER: "svc-secret-123",
                },
                json={"tool_name": "list_sources"},
            )
            assert r.status_code == 403

            # Cross-project intel -> 403
            r = await client.get(
                f"/internal/v1/projects/{other_prj.id}/intel",
                headers={
                    PRINCIPAL_HEADER: f"Bearer {analyst_tok}",
                    SERVICE_AUTH_HEADER: "svc-secret-123",
                },
            )
            assert r.status_code == 403

            # Same-project intel -> 200
            r = await client.get(
                "/internal/v1/projects/prj_default/intel",
                headers={
                    PRINCIPAL_HEADER: f"Bearer {analyst_tok}",
                    SERVICE_AUTH_HEADER: "svc-secret-123",
                },
            )
            assert r.status_code == 200
            assert r.json()["project_id"] == "prj_default"

            # Auth refresh returns valid JWT bound to same subject/project
            ref = await client.post(
                "/internal/v1/auth/refresh",
                headers={
                    PRINCIPAL_HEADER: f"Bearer {analyst_tok}",
                    SERVICE_AUTH_HEADER: "svc-secret-123",
                },
            )
            assert ref.status_code == 200
            new_ctx = verify_principal_token(ref.json()["token"], settings)
            assert new_ctx.sub == "a" and new_ctx.project_id == "prj_default"
    finally:
        await svc.close()

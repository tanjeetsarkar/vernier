"""Milestone 5.3 tests: Fernet secrets, redaction, Auth modes (`local`/`forward_auth`/`oidc`), and RBAC."""

from __future__ import annotations

import json
import time
from pathlib import Path

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from pydantic import SecretStr

from omni_bi.api.app import create_app
from omni_bi.config import Settings
from omni_bi.harness.llm import MockLLMClient
from omni_bi.pipeline.models import SyncSchedule
from omni_bi.redact import redact_text
from omni_bi.security.auth import hash_password
from omni_bi.security.secrets import SecretsCipher, SecretsError, generate_master_key
from omni_bi.services import build_services


def test_secrets_cipher_roundtrip_tamper_and_redaction() -> None:
    key = generate_master_key()
    cipher = SecretsCipher(key)
    ct = cipher.encrypt_json({"api_key": "super-secret", "url": "https://api.example.com"})
    assert ct.startswith("fernet:v1:")
    assert cipher.decrypt_json(ct)["api_key"] == "super-secret"
    assert "[redacted-secret]" in redact_text(f"token is {ct}")

    other = SecretsCipher(generate_master_key())
    with pytest.raises(SecretsError):
        other.decrypt_text(ct)

    missing = SecretsCipher(None)
    with pytest.raises(SecretsError):
        missing.encrypt_text("hello")


async def test_local_auth_argon2_login_cookie_and_session(tmp_path: Path) -> None:
    pw_hash = hash_password("correct horse battery staple")
    settings = Settings(
        omni_data_dir=tmp_path,
        store_backend="sqlite",
        blob_backend="local",
        bus_backend="memory",
        llm_provider="mock",
        omni_bi_auth_mode="local",
        omni_admin_username="owner",
        omni_admin_password_hash=SecretStr(pw_hash),
        omni_session_secret=SecretStr("session-signing-secret-xyz"),
    )
    services = await build_services(settings, llm=MockLLMClient())
    app = create_app(settings, services=services)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            from omni_bi.harness.runner import RunManager

            app.state.services = services
            app.state.runs = RunManager(services)
            unauth = await client.get("/v1/datasets")
            assert unauth.status_code == 401

            bad = await client.post(
                "/v1/auth/login", json={"username": "owner", "password": "wrong"}
            )
            assert bad.status_code == 401

            ok = await client.post(
                "/v1/auth/login",
                json={"username": "owner", "password": "correct horse battery staple"},
            )
            assert ok.status_code == 200
            assert ok.json()["role"] == "admin"

            me = await client.get("/v1/auth/me")
            assert me.status_code == 200
            assert me.json()["subject"] == "owner"

            datasets = await client.get("/v1/datasets")
            assert datasets.status_code == 200

            await client.post("/v1/auth/logout")
            after_logout = await client.get("/v1/datasets")
            assert after_logout.status_code == 401
    finally:
        await services.close()


async def test_forward_auth_rbac_matrix_and_fernet_schedule_decryption(tmp_path: Path) -> None:
    master_key = generate_master_key()
    cipher = SecretsCipher(master_key)
    settings = Settings(
        omni_data_dir=tmp_path,
        store_backend="sqlite",
        blob_backend="local",
        bus_backend="memory",
        llm_provider="mock",
        omni_bi_auth_mode="forward_auth",
        omni_bi_master_key=SecretStr(master_key),
    )
    services = await build_services(settings, llm=MockLLMClient())
    app = create_app(settings, services=services)
    try:
        # Store Fernet-encrypted sync schedule.
        await services.store.upsert_sync_schedule(
            SyncSchedule(
                schedule_id="sch_enc_1",
                project_id="prj_default",
                source_id="src_enc_1",
                ingestor_name="web_url",
                cron_expr="0 */6 * * *",
                config_encrypted=cipher.encrypt_json({"url": "https://example.com/feed"}),
            )
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            from omni_bi.harness.runner import RunManager

            app.state.services = services
            app.state.runs = RunManager(services)

            # Missing header -> 401
            assert (await client.get("/v1/datasets")).status_code == 401

            # Viewer can read, cannot ingest or approve or write secrets.
            viewer = {"Remote-User": "alice", "Remote-Groups": "viewers"}
            assert (await client.get("/v1/datasets", headers=viewer)).status_code == 200
            assert (
                await client.post(
                    "/v1/semantic",
                    headers=viewer,
                    json={"kind": "glossary", "name": "g", "description": "d"},
                )
            ).status_code == 403
            assert (
                await client.post(
                    "/v1/approvals/apr_none/decide",
                    headers=viewer,
                    json={"decision": "approved"},
                )
            ).status_code == 403

            # Analyst can create semantic entry & trigger encrypted pipeline sync, cannot approve.
            analyst = {"Remote-User": "bob", "Remote-Groups": "analyst"}
            assert (
                await client.post(
                    "/v1/semantic",
                    headers=analyst,
                    json={"kind": "glossary", "name": "g_bob", "description": "d"},
                )
            ).status_code == 201
            sync_res = await client.post(
                "/v1/pipelines/src_enc_1/sync", headers=analyst, json={"project_id": "prj_default"}
            )
            assert sync_res.status_code == 202
            assert (
                await client.post(
                    "/v1/approvals/apr_none/decide",
                    headers=analyst,
                    json={"decision": "approved"},
                )
            ).status_code == 403
            assert (
                await client.put(
                    "/v1/admin/secrets/apprise_urls",
                    headers=analyst,
                    json={"value": "json://example.com"},
                )
            ).status_code == 403

            # Approver passes RBAC check (gets 404 for non-existent approval, not 403).
            approver = {"Remote-User": "carol", "Remote-Groups": "approver"}
            assert (
                await client.post(
                    "/v1/approvals/apr_none/decide",
                    headers=approver,
                    json={"decision": "approved"},
                )
            ).status_code == 404

            # Admin can store encrypted secret (plaintext never returned).
            admin = {"Remote-User": "dave", "Remote-Groups": "admin"}
            put_res = await client.put(
                "/v1/admin/secrets/apprise_urls",
                headers=admin,
                json={"value": "slack://AAA/BBB/CCC"},
            )
            assert put_res.status_code == 200
            assert "slack://" not in put_res.text
            listed = await client.get("/v1/admin/secrets", headers=admin)
            assert listed.status_code == 200
            assert "slack://" not in listed.text
    finally:
        await services.close()


async def test_oidc_pkce_and_jwks_flow(tmp_path: Path) -> None:
    from jwt.algorithms import RSAAlgorithm

    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_jwk = json.loads(RSAAlgorithm.to_jwk(private_key.public_key()))
    public_jwk["kid"] = "k1"
    public_jwk["alg"] = "RS256"
    public_jwk["use"] = "sig"
    pem = private_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    issuer = "https://idp.example.com"
    client_id = "vernier-app"
    id_token = jwt.encode(
        {
            "iss": issuer,
            "aud": client_id,
            "sub": "usr_123",
            "email": "eve@example.com",
            "groups": ["vernier-approver"],
            "iat": int(time.time()),
            "exp": int(time.time()) + 300,
        },
        pem,
        algorithm="RS256",
        headers={"kid": "k1"},
    )

    def oidc_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/.well-known/openid-configuration"):
            return httpx.Response(
                200,
                json={
                    "authorization_endpoint": f"{issuer}/authorize",
                    "token_endpoint": f"{issuer}/token",
                    "jwks_uri": f"{issuer}/jwks",
                },
            )
        if request.url.path.endswith("/token"):
            return httpx.Response(200, json={"id_token": id_token})
        if request.url.path.endswith("/jwks"):
            return httpx.Response(200, json={"keys": [public_jwk]})
        return httpx.Response(404)

    settings = Settings(
        omni_data_dir=tmp_path,
        store_backend="sqlite",
        blob_backend="local",
        bus_backend="memory",
        llm_provider="mock",
        omni_bi_auth_mode="oidc",
        omni_oidc_issuer=issuer,
        omni_oidc_client_id=client_id,
        omni_oidc_redirect_uri="http://testserver/v1/auth/oidc/callback",
        omni_session_secret=SecretStr("oidc-session-secret"),
    )
    services = await build_services(settings, llm=MockLLMClient())
    services.extras["oidc_transport"] = httpx.MockTransport(oidc_handler)
    app = create_app(settings, services=services)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver", follow_redirects=False
        ) as client:
            app.state.services = services
            start = await client.get("/v1/auth/oidc/login")
            assert start.status_code == 302
            loc = start.headers["location"]
            assert "code_challenge_method=S256" in loc
            state = loc.split("state=", 1)[1].split("&", 1)[0]

            cb = await client.get(f"/v1/auth/oidc/callback?code=abc&state={state}")
            assert cb.status_code == 200
            assert cb.json()["role"] == "approver"
            assert cb.json()["email"] == "eve@example.com"

            me = await client.get("/v1/auth/me")
            assert me.status_code == 200
            assert me.json()["subject"] == "usr_123"
    finally:
        await services.close()

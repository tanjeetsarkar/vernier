"""v2.1 Phase 1 tests: DB-backed limits, Pub/Sub hot-reload, providers, admin users & 429 quotas."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr

from omni_bi.api.app import create_app
from omni_bi.config import Settings
from omni_bi.provider_probe import validate_provider_url
from omni_bi.security.secrets import generate_master_key
from omni_bi.services import build_services
from omni_bi.telemetry_usage import current_month_utc, record_usage
from vernier_contracts.settings_v2 import USER_MEMORY_CHAR_LIMIT
from vernier_contracts.streams import CHANNEL_SETTINGS_UPDATED
from vernier_harness.config import HarnessSettings
from vernier_harness.llm import OpenAIHarnessLLM
from vernier_harness.orchestrator import HarnessOrchestrator
from vernier_harness.sandbox_client import SandboxClient


def _make_settings(tmp_path: Path, *, auth_required: bool = False, master_key: str | None = None, allow_private_llm: bool = False) -> Settings:
    return Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        omni_data_dir=tmp_path / "data",
        store_backend="sqlite",
        blob_backend="local",
        bus_backend="memory",
        llm_provider="mock",
        omni_auth_required=auth_required,
        omni_bi_auth_mode="local",
        omni_bi_master_key=SecretStr(master_key) if master_key else None,
        omni_session_secret=SecretStr("test-session-secret-0123456789abcdef"),
        allow_private_llm_hosts=allow_private_llm,
    )


async def test_limits_and_providers_rbac_encryption_and_ssrf(tmp_path: Path) -> None:
    master_key = generate_master_key()
    settings = _make_settings(tmp_path, master_key=master_key, allow_private_llm=False)
    services = await build_services(settings)
    app = create_app(settings, services=services)
    try:
        async with (
            app.router.lifespan_context(app),
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
        ):
            # Update live limits via Admin API
            put_res = await client.put(
                "/v1/admin/settings/limits",
                json={
                    "max_steps": 7,
                    "max_tool_calls": 15,
                    "max_tokens_per_run": 80_000,
                    "wall_clock_seconds": 300,
                    "llm_timeout_seconds": 45,
                    "sandbox_timeout_seconds": 20,
                    "max_report_slots": 8,
                    "default_org_monthly_tokens": 5_000_000,
                    "default_user_monthly_tokens": 500_000,
                    "default_user_monthly_usd": 12.5,
                    "warn_at_percent": 75,
                },
            )
            assert put_res.status_code == 200, put_res.text
            assert services.runtime_config.effective_limits().max_steps == 7
            assert services.runtime_config.effective_limits().llm_timeout_seconds == 45

            # Default OpenRouter + local Ollama embedding providers are seeded at startup
            default_provs = await client.get("/v1/admin/providers")
            assert default_provs.status_code == 200
            seeded_ids = {p["provider_id"] for p in default_provs.json()}
            assert {"openrouter", "ollama-local"} <= seeded_ids
            or_prov = next(p for p in default_provs.json() if p["provider_id"] == "openrouter")
            assert or_prov["has_api_key"] is False
            assert [m["model_id"] for m in or_prov["models"]] == ["openrouter/free"]

            # Update seeded OpenRouter provider with encrypted key and verify masking
            secret_value = "sk-super-secret-value-9876"
            prov_res = await client.put(
                "/v1/admin/providers/openrouter",
                json={
                    "provider_id": "openrouter",
                    "display_name": "OpenRouter",
                    "kind": "openrouter",
                    "base_url": "https://openrouter.ai/api/v1",
                    "api_key": secret_value,
                    "enabled": True,
                    "models": [
                        {
                            "model_id": "anthropic/claude-sonnet-4",
                            "provider_id": "openrouter",
                            "display_name": "Claude Sonnet 4",
                            "tier": "deep_research",
                            "context_window": 200000,
                            "input_cost_per_1m_usd": 3.0,
                            "output_cost_per_1m_usd": 15.0,
                            "user_selectable": True,
                            "supports_vision": True,
                        }
                    ],
                },
            )
            assert prov_res.status_code == 200, prov_res.text
            assert secret_value not in prov_res.text
            body = prov_res.json()
            assert body["has_api_key"] is True
            assert body["api_key_hint"] == "…9876"

            # Verify ciphertext stored encrypted in DB
            raw = await services.store.get_llm_provider("openrouter")
            assert raw is not None
            assert str(raw["encrypted_api_key"]).startswith("fernet:v1:")
            assert secret_value not in str(raw["encrypted_api_key"])

            # Available models reflects admin catalog
            avail = await client.get("/v1/models/available")
            assert avail.status_code == 200
            assert [m["model_id"] for m in avail.json()] == ["anthropic/claude-sonnet-4"]

            # Test connection uses mocked transport; SSRF rejects localhost when ALLOW_PRIVATE_LLM_HOSTS=false
            def _handler(req: httpx.Request) -> httpx.Response:
                assert req.headers.get("authorization") == f"Bearer {secret_value}"
                return httpx.Response(200, json={"data": [{"id": "m1"}, {"id": "m2"}]})

            services.extras["provider_test_transport"] = httpx.MockTransport(_handler)
            services.extras["provider_test_resolver"] = lambda _host: ["93.184.216.34"]
            test_ok = await client.post("/v1/admin/providers/openrouter/test")
            assert test_ok.status_code == 200
            assert test_ok.json()["ok"] is True
            assert test_ok.json()["model_count"] == 2

            # Audit log never leaks raw API key
            audits = await client.get("/v1/admin/audit?limit=20")
            assert secret_value not in audits.text

            # Reject private URL when ALLOW_PRIVATE_LLM_HOSTS=false
            with pytest.raises(ValueError):
                validate_provider_url("http://127.0.0.1:11434/v1/models", allow_private_hosts=False)
            # Allow loopback when ALLOW_PRIVATE_LLM_HOSTS=true, but ALWAYS block metadata IP
            validate_provider_url("http://127.0.0.1:11434/v1/models", allow_private_hosts=True)
            with pytest.raises(ValueError):
                validate_provider_url("http://169.254.169.254/latest/meta-data", allow_private_hosts=True)
            with pytest.raises(ValueError):
                validate_provider_url("http://metadata.google.internal/computeMetadata/v1", allow_private_hosts=True)

            # Preferences + USER.md char limit
            pref_res = await client.patch(
                "/v1/settings/me",
                json={
                    "preferences": {
                        "theme": "dark",
                        "default_model_id": "anthropic/claude-sonnet-4",
                        "default_export_format": "docx",
                        "include_fact_check_appendix": False,
                        "notifications_enabled": True,
                    },
                    "user_memory": "Prefer direct SQL citations.",
                },
            )
            assert pref_res.status_code == 200
            assert pref_res.json()["user_memory"] == "Prefer direct SQL citations."
            too_long = await client.patch(
                "/v1/settings/me",
                json={"user_memory": "x" * (USER_MEMORY_CHAR_LIMIT + 1)},
            )
            assert too_long.status_code == 422

            # Non-allowlisted default model rejected with 403
            bad_model = await client.patch(
                "/v1/settings/me",
                json={"default_model_id": "not-allowed/model"},
            )
            assert bad_model.status_code == 403
    finally:
        await services.close()


async def test_provider_encrypt_fails_closed_without_master_key(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path, master_key=None)
    services = await build_services(settings)
    app = create_app(settings, services=services)
    try:
        async with (
            app.router.lifespan_context(app),
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
        ):
            res = await client.post(
                "/v1/admin/providers",
                json={
                    "provider_id": "openai",
                    "display_name": "OpenAI",
                    "kind": "openai",
                    "api_key": "sk-test-1234",
                    "models": [],
                    "enabled": True,
                },
            )
            assert res.status_code == 503
    finally:
        await services.close()


async def test_admin_users_crud_rbac_and_429_user_quota(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path, auth_required=True, master_key=generate_master_key())
    services = await build_services(settings)
    app = create_app(settings, services=services)
    try:
        # Bootstrap initial admin in local_users so auth_required=True can sign in.
        from omni_bi.security.auth import hash_password

        admin_row = await services.store.create_local_user(
            "admin@vernier.local", hash_password("AdminPass123!"), "admin"
        )
        async with (
            app.router.lifespan_context(app),
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
        ):
            login_admin = await client.post(
                "/v1/auth/login",
                json={"username": "admin@vernier.local", "password": "AdminPass123!"},
            )
            assert login_admin.status_code == 200

            # Cannot disable last active admin
            last_admin = await client.patch(
                f"/v1/admin/users/{admin_row['user_id']}",
                json={"disabled": True},
            )
            assert last_admin.status_code == 409

            # Create analyst with tight token limit (1000 tokens)
            created = await client.post(
                "/v1/admin/users",
                json={
                    "email": "alice@vernier.local",
                    "password": "AlicePassword1!",
                    "role": "analyst",
                    "monthly_token_limit": 1_000,
                    "monthly_usd_limit": 5.0,
                },
            )
            assert created.status_code == 201, created.text
            alice = created.json()
            assert alice["monthly_token_limit"] == 1_000

            # Sign in as Alice and verify RBAC lockout on /v1/admin/*
            await client.post("/v1/auth/logout")
            login_alice = await client.post(
                "/v1/auth/login",
                json={"username": "alice@vernier.local", "password": "AlicePassword1!"},
            )
            assert login_alice.status_code == 200
            assert (await client.get("/v1/admin/users")).status_code == 403
            assert (await client.put("/v1/admin/settings/limits", json={})).status_code == 403

            # Record usage past Alice's monthly_token_limit -> POST /v1/threads/{id}/runs returns 429
            thr = await client.post("/v1/threads", json={"title": "Quota test"})
            assert thr.status_code == 201
            await record_usage(
                services.store,
                event_kind="llm",
                project_id="prj_default",
                user_id=alice["user_id"],
                prompt_tokens=900,
                completion_tokens=200,
                estimated_cost_usd=0.01,
            )
            blocked = await client.post(
                f"/v1/threads/{thr.json()['id']}/runs",
                json={"prompt": "Hello"},
            )
            assert blocked.status_code == 429
            assert blocked.headers.get("X-Vernier-Budget-Scope") == "user"
            assert "token budget" in blocked.json()["detail"].lower()

            # Reset Alice's limit to NULL (org default) as admin and verify USD cap works too
            await client.post("/v1/auth/logout")
            await client.post(
                "/v1/auth/login",
                json={"username": "admin@vernier.local", "password": "AdminPass123!"},
            )
            reset = await client.patch(
                f"/v1/admin/users/{alice['user_id']}",
                json={"monthly_token_limit": None, "monthly_usd_limit": 0.005},
            )
            assert reset.status_code == 200
            assert reset.json()["monthly_token_limit"] is None
            assert reset.json()["monthly_usd_limit"] == 0.005

            # Lock Alice -> login fails with 401
            locked = await client.patch(
                f"/v1/admin/users/{alice['user_id']}",
                json={"disabled": True},
            )
            assert locked.status_code == 200
            await client.post("/v1/auth/logout")
            denied = await client.post(
                "/v1/auth/login",
                json={"username": "alice@vernier.local", "password": "AlicePassword1!"},
            )
            assert denied.status_code == 401

            # Verify month query in /v1/admin/users reports Alice's MTD tokens
            await client.post(
                "/v1/auth/login",
                json={"username": "admin@vernier.local", "password": "AdminPass123!"},
            )
            users_list = await client.get(f"/v1/admin/users?month={current_month_utc()}")
            alice_row = next(u for u in users_list.json() if u["user_id"] == alice["user_id"])
            assert alice_row["tokens_used_mtd"] == 1_100
    finally:
        await services.close()


async def test_harness_settings_pubsub_hot_reload_and_per_call_timeouts() -> None:
    db_state: dict[str, Any] = {"max_steps": 6, "llm_timeout_seconds": 33, "sandbox_timeout_seconds": 19}

    class FakePubSub:
        def __init__(self) -> None:
            self.queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()

        async def subscribe(self, channel: str) -> None:
            assert channel == CHANNEL_SETTINGS_UPDATED

        async def get_message(self, ignore_subscribe_messages: bool = True, timeout: float = 1.0) -> dict[str, Any] | None:  # noqa: ASYNC109
            del ignore_subscribe_messages
            try:
                return await asyncio.wait_for(self.queue.get(), timeout=timeout)
            except TimeoutError:
                return None

        async def unsubscribe(self, _channel: str) -> None:
            return None

        async def aclose(self) -> None:
            return None

    fake_pubsub = FakePubSub()

    class FakeRedis:
        def pubsub(self) -> FakePubSub:
            return fake_pubsub

    class FakePg:
        async def get_runtime_limits(self) -> dict[str, Any]:
            return dict(db_state)

    class DummyLLM:
        model = "mock"
        fast_model = "mock"

        async def chat(self, *_args: Any, **_kwargs: Any) -> Any:
            return None

    sandbox = SandboxClient(base_url="http://sandbox.local", timeout_seconds=60.0)
    orch = HarnessOrchestrator(
        settings=HarnessSettings(_env_file=None),  # pyright: ignore[reportCallIssue]
        pg=FakePg(),  # type: ignore[arg-type]
        redis_client=FakeRedis(),
        llm=DummyLLM(),  # type: ignore[arg-type]
        sandbox=sandbox,
    )
    orch._stop = asyncio.Event()
    task = asyncio.create_task(orch._settings_reload_loop())
    try:
        await asyncio.sleep(0.1)
        assert orch._live_limits.max_steps == 6
        assert orch._live_limits.llm_timeout_seconds == 33.0
        assert sandbox.timeout_seconds == 19.0

        db_state["max_steps"] = 14
        db_state["llm_timeout_seconds"] = 52
        db_state["sandbox_timeout_seconds"] = 27
        fake_pubsub.queue.put_nowait({"type": "message", "data": json.dumps({"category": "limits"})})
        await asyncio.sleep(0.2)

        assert orch._live_limits.max_steps == 14
        assert orch._live_limits.llm_timeout_seconds == 52.0
        assert sandbox.timeout_seconds == 27.0
    finally:
        orch._stop.set()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await sandbox.close()


async def test_openai_harness_llm_applies_per_call_timeout() -> None:
    seen_timeouts: list[float] = []

    class FakeCompletions:
        def __init__(self, timeout: float) -> None:
            self._timeout = timeout

        async def create(self, **_kwargs: Any) -> Any:
            seen_timeouts.append(self._timeout)
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content="ok", tool_calls=[]))],
                usage=SimpleNamespace(prompt_tokens=1, completion_tokens=1),
            )

    class FakeClient:
        def __init__(self, timeout: float = 120.0) -> None:
            self.chat = SimpleNamespace(completions=FakeCompletions(timeout))

        def with_options(self, *, timeout: float) -> FakeClient:
            return FakeClient(timeout=timeout)

    llm = object.__new__(OpenAIHarnessLLM)
    llm.model = "test"
    llm.fast_model = "test"
    llm._max_transient_retries = 0
    llm._retry_base_delay = 0.0
    llm._client = FakeClient(120.0)  # type: ignore[assignment]

    await llm.chat([{"role": "user", "content": "hi"}], [], timeout_seconds=42.0)
    await llm.chat([{"role": "user", "content": "hi"}], [], timeout_seconds=15.0)
    assert seen_timeouts == [42.0, 15.0]

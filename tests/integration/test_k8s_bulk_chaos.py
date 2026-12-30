"""Opt-in live Kubernetes chaos & hot-reload test (`pytest -m k8s`).

Requires a running kind/K8s deployment with >= 2 `vernier-harness` replicas and `K8S_BASE_URL`
set (e.g. `http://127.0.0.1:8000`). Skipped automatically during offline `pytest`.
"""

from __future__ import annotations

import asyncio
import io
import os
import subprocess
import time
import zipfile

import httpx
import pytest


def _make_tier_a_zip(name: str, marker: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            f"{name}/SKILL.md",
            f"---\nname: {name}\ndescription: {marker}\nallowed-tools: [list_sources]\n---\n\n# {marker}\n",
        )
    return buf.getvalue()


@pytest.mark.k8s
async def test_k8s_bulk_batch_survives_harness_pod_kill() -> None:
    base_url = os.environ.get("K8S_BASE_URL", "").rstrip("/")
    namespace = os.environ.get("K8S_NAMESPACE", "vernier")
    kubectl = os.environ.get("KUBECTL", "kubectl")
    if not base_url:
        pytest.skip("K8S_BASE_URL not set")

    async with httpx.AsyncClient(base_url=base_url, timeout=30.0) as client:
        idem = f"k8s-chaos-{int(time.time())}"
        res = await client.post(
            "/v1/batches",
            params={"project_id": "prj_default"},
            json={
                "job_type": "bulk_research",
                "idempotency_key": idem,
                "max_in_flight": 5,
                "max_retries": 3,
                "items": [{"prompt": f"Quick status check {i}"} for i in range(50)],
            },
        )
        assert res.status_code == 201, res.text
        batch_id = res.json()["batch"]["batch_id"]

        # Delete one Harness pod mid-batch and verify XAUTOCLAIM resumes remaining items.
        raw_pods = await asyncio.to_thread(
            subprocess.check_output,
            [kubectl, "-n", namespace, "get", "pods", "-l", "app=vernier-harness", "-o", "name"],
            text=True,
        )
        pods = raw_pods.strip().splitlines()
        assert pods, "no vernier-harness pods found"
        await asyncio.to_thread(
            subprocess.check_call,
            [kubectl, "-n", namespace, "delete", pods[0], "--wait=false"],
        )

        deadline = time.monotonic() + 300.0
        final_batch = None
        while time.monotonic() < deadline:
            detail = (
                await client.get(f"/v1/batches/{batch_id}", params={"project_id": "prj_default"})
            ).json()
            final_batch = detail["batch"]
            if final_batch["status"] in ("completed", "partial_failed", "failed"):
                break
            await asyncio.sleep(3.0)

        assert final_batch is not None
        assert final_batch["status"] == "completed", final_batch
        assert final_batch["completed_items"] == 50


@pytest.mark.k8s
async def test_k8s_plugin_hot_reload_propagates_without_restart() -> None:
    base_url = os.environ.get("K8S_BASE_URL", "").rstrip("/")
    namespace = os.environ.get("K8S_NAMESPACE", "vernier")
    kubectl = os.environ.get("KUBECTL", "kubectl")
    if not base_url:
        pytest.skip("K8S_BASE_URL not set")

    slug = f"chaos-reload-{int(time.time())}"
    bundle = _make_tier_a_zip(slug, f"Hot reload probe {slug}")
    async with httpx.AsyncClient(base_url=base_url, timeout=30.0) as client:
        r_inst = await client.post(
            "/v1/plugins/install",
            files={"file": (f"{slug}.zip", bundle, "application/zip")},
            data={"scope": "project", "project_id": "prj_default"},
        )
        assert r_inst.status_code == 201, r_inst.text
        plugin_id = r_inst.json()["plugin"]["plugin_id"]

        t0 = time.monotonic()
        r_app = await client.post(f"/v1/plugins/{plugin_id}/approve")
        assert r_app.status_code == 200, r_app.text

        seen = False
        while time.monotonic() - t0 < 2.0:
            logs = await asyncio.to_thread(
                subprocess.check_output,
                [kubectl, "-n", namespace, "logs", "-l", "app=vernier-harness", "--tail=80"],
                text=True,
            )
            if f"plugin_id={plugin_id}" in logs and "plugin.reloaded" in logs:
                seen = True
                break
            await asyncio.sleep(0.2)
        assert seen, f"plugin.reloaded for {plugin_id} did not propagate within 2s"

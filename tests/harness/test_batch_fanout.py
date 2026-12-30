"""Phase 5 test: 50-item bulk batch with 5 poison pills completes 45 and quarantines 5 to DLQ."""

from __future__ import annotations

from typing import Any, cast

from vernier_contracts.batches import BatchSubJobMessage
from vernier_contracts.streams import STREAM_DLQ, STREAM_HARNESS_BATCH
from vernier_harness.batch_runner import process_batch_entry
from vernier_harness.config import HarnessSettings
from vernier_harness.llm import MockHarnessLLM, MockTurn
from vernier_harness.pg_store import HarnessPgStore
from vernier_harness.skills_runtime import SkillRegistryCache


class _FakeRedis:
    def __init__(self) -> None:
        self.dlq: list[dict[str, Any]] = []
        self.acked: list[str] = []
        self.requeued: list[dict[str, Any]] = []

    async def xadd(self, stream: str, fields: dict[str, Any], **_kw: Any) -> str:
        if stream == STREAM_DLQ:
            self.dlq.append(dict(fields))
        elif stream == STREAM_HARNESS_BATCH:
            self.requeued.append(dict(fields))
        return f"{len(self.dlq) + len(self.requeued)}-0"

    async def xack(self, _stream: str, _group: str, entry_id: str) -> int:
        self.acked.append(entry_id)
        return 1


class _FakeBatchPg:
    def __init__(self, total: int, max_in_flight: int = 5) -> None:
        self.total = total
        self.max_in_flight = max_in_flight
        self.items: dict[str, dict[str, Any]] = {
            f"item_{i}": {"status": "queued", "attempts": 0, "max_retries": 2}
            for i in range(total)
        }
        self.status = "queued"

    def _rollup(self) -> dict[str, Any]:
        completed = sum(1 for v in self.items.values() if v["status"] == "completed")
        failed = sum(1 for v in self.items.values() if v["status"] in ("failed", "dlq"))
        pending = sum(1 for v in self.items.values() if v["status"] in ("queued", "running"))
        if pending > 0:
            self.status = "running"
        elif completed == self.total:
            self.status = "completed"
        elif completed > 0 and failed > 0:
            self.status = "partial_failed"
        else:
            self.status = "failed"
        return {
            "status": self.status,
            "completed_items": completed,
            "failed_items": failed,
        }

    async def claim_batch_item(self, item_id: str) -> tuple[dict[str, Any] | None, bool]:
        item = self.items.get(item_id)
        if item is None or item["status"] != "queued":
            return None, False
        running = sum(1 for v in self.items.values() if v["status"] == "running")
        if running >= self.max_in_flight:
            return None, True
        item["status"] = "running"
        item["attempts"] += 1
        self._rollup()
        return {"item_id": item_id, **item}, False

    async def complete_batch_item(
        self, item_id: str, *, run_id: str | None = None, result_json: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        del run_id, result_json
        self.items[item_id]["status"] = "completed"
        return self._rollup()

    async def fail_batch_item(
        self, item_id: str, *, error: str, retryable: bool = True
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        item = self.items[item_id]
        item["status"] = (
            "queued" if (retryable and item["attempts"] < item["max_retries"]) else "dlq"
        )
        item["error"] = error
        return dict(item), self._rollup()

    async def create_batch_run(self, **_kw: Any) -> None:
        return None


async def test_50_item_batch_with_5_poison_pills(monkeypatch: Any, tmp_path: Any) -> None:
    import vernier_harness.batch_runner as batch_mod

    class _FakeLoop:
        def __init__(self, **_kw: Any) -> None:
            pass

        async def execute(self, job: Any) -> str:
            if "FAIL_TRANSIENT" in job.prompt:
                raise RuntimeError("upstream boom")
            return "completed"

    monkeypatch.setattr(batch_mod, "HarnessLoop", _FakeLoop)

    pg = _FakeBatchPg(total=50, max_in_flight=5)
    redis = _FakeRedis()
    settings = HarnessSettings(_env_file=None, plugin_cache_dir=tmp_path)  # pyright: ignore[reportCallIssue]
    cache = SkillRegistryCache(pg=cast(HarnessPgStore, pg), cache_dir=tmp_path / "cache")

    async def _noop_pub(_run_id: str, _et: str, _p: dict[str, Any]) -> None:
        return None

    # 3 malformed items (empty prompt -> non-retryable DLQ) + 2 failing items exhausting retries.
    malformed_indices = {3, 11, 24}
    failing_indices = {37, 49}
    outcomes: list[str] = []
    for i in range(50):
        payload = (
            {"prompt": ""}
            if i in malformed_indices
            else {"prompt": f"FAIL_TRANSIENT entity {i}"}
            if i in failing_indices
            else {"prompt": f"Sweep entity {i}"}
        )
        msg = BatchSubJobMessage(
            batch_id="bat_50",
            item_id=f"item_{i}",
            item_index=i,
            project_id="prj_default",
            user_id="alice",
            job_type="bulk_research",
            payload_json=payload,
            principal_token="fake-jwt",
            max_retries=2,
        )
        raw = msg.model_dump_json()
        out = await process_batch_entry(
            settings=settings,
            pg=cast(HarnessPgStore, pg),
            redis_client=redis,
            llm=MockHarnessLLM([MockTurn(content="ok")]),
            publish_event=_noop_pub,
            skill_cache=cache,
            sandbox=None,
            http_client=None,
            entry_id=f"{i}-0",
            fields={"subjob": raw},
        )
        outcomes.append(out)

    # Drain retry queue once: failing items hit max_retries=2 -> DLQ.
    assert len(redis.requeued) == 2
    retry_batch = list(redis.requeued)
    redis.requeued.clear()
    for idx, fields in enumerate(retry_batch):
        outcomes.append(
            await process_batch_entry(
                settings=settings,
                pg=cast(HarnessPgStore, pg),
                redis_client=redis,
                llm=MockHarnessLLM([MockTurn(content="ok")]),
                publish_event=_noop_pub,
                skill_cache=cache,
                sandbox=None,
                http_client=None,
                entry_id=f"retry-{idx}-0",
                fields=fields,
            )
        )

    assert outcomes.count("completed") == 45
    assert outcomes.count("retrying") == 2
    assert outcomes.count("dlq") == 5
    assert len(redis.dlq) == 5
    assert len(redis.acked) == 52
    rollup = pg._rollup()
    assert rollup["status"] == "partial_failed"
    assert rollup["completed_items"] == 45
    assert rollup["failed_items"] == 5


async def test_batch_rejects_unsupported_job_type(tmp_path: Any) -> None:
    pg = _FakeBatchPg(total=1, max_in_flight=1)
    redis = _FakeRedis()
    settings = HarnessSettings(_env_file=None, plugin_cache_dir=tmp_path)  # pyright: ignore[reportCallIssue]
    cache = SkillRegistryCache(pg=cast(HarnessPgStore, pg), cache_dir=tmp_path / "cache")

    async def _noop_pub(_run_id: str, _et: str, _p: dict[str, Any]) -> None:
        return None

    msg = BatchSubJobMessage(
        batch_id="bat_bad",
        item_id="item_0",
        item_index=0,
        project_id="prj_default",
        user_id="alice",
        job_type="bulk_transform",
        payload_json={"transform": "noop"},
        principal_token="fake-jwt",
    )
    out = await process_batch_entry(
        settings=settings,
        pg=cast(HarnessPgStore, pg),
        redis_client=redis,
        llm=MockHarnessLLM([MockTurn(content="ok")]),
        publish_event=_noop_pub,
        skill_cache=cache,
        sandbox=None,
        http_client=None,
        entry_id="0-0",
        fields={"subjob": msg.model_dump_json()},
    )
    assert out == "dlq"
    assert len(redis.dlq) == 1
    assert pg.items["item_0"]["status"] == "dlq"

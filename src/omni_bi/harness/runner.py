"""Run lifecycle: start, cancel, approve/reject (exactly-once), and crash recovery.

Runs execute as in-process asyncio tasks (no broker in v1). A paused run holds no task; the
approval endpoint resolves the pending request with a compare-and-set so concurrent clicks
execute the action at most once, then resumes the loop in a new task.
"""

from __future__ import annotations

import asyncio
import logging

from omni_bi.harness.engine import RunEngine
from omni_bi.harness.events import EventBus, RunEventBus
from omni_bi.harness.reflector import Reflector
from omni_bi.models import TERMINAL_STATUSES, ApprovalRequest, Run, new_id, utcnow
from omni_bi.redact import redact_text
from omni_bi.security.audit import record_audit_event
from omni_bi.services import Services

log = logging.getLogger(__name__)


class NotFoundError(LookupError):
    pass


class ConflictError(RuntimeError):
    pass


class RunManager:
    def __init__(self, services: Services, bus: RunEventBus | None = None) -> None:
        self.services = services
        self.store = services.store
        self.bus: RunEventBus = bus or services.bus or EventBus(services.store)
        self.reflector = Reflector(self.store)
        self.engine = RunEngine(services, self.bus, self.reflector)
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._user_ids: dict[str, str] = {}

    async def start(
        self,
        thread_id: str,
        prompt: str,
        *,
        project_id: str | None = None,
        user_id: str = "local",
    ) -> Run:
        thread = await self.store.get_thread(thread_id)
        if thread is None or (project_id is not None and project_id != thread.project_id):
            raise NotFoundError("thread not found")
        now = utcnow()
        run = Run(
            id=new_id("run"),
            thread_id=thread_id,
            project_id=thread.project_id,
            prompt=prompt,
            created_at=now,
            updated_at=now,
        )
        await self.store.create_run(run)
        await self.services.maybe_auto_name_project(thread.project_id, seed=prompt, run_id=run.id)
        self._user_ids[run.id] = user_id or "local"
        self._spawn(run.id, user_id=self._user_ids[run.id])
        return run

    def _spawn(
        self, run_id: str, approval_id: str | None = None, *, user_id: str = "local"
    ) -> None:
        task = asyncio.create_task(
            self.engine.run(run_id, resume_approval_id=approval_id, user_id=user_id),
            name=f"run:{run_id}",
        )
        self._tasks[run_id] = task
        task.add_done_callback(
            lambda t: self._tasks.pop(run_id, None) if self._tasks.get(run_id) is t else None
        )

    async def wait(self, run_id: str) -> None:
        """Await the active segment of a run (used by tests and the CLI)."""
        task = self._tasks.get(run_id)
        if task is not None:
            await asyncio.gather(task, return_exceptions=True)
        await self.reflector.drain()

    def is_running(self, run_id: str) -> bool:
        task = self._tasks.get(run_id)
        return task is not None and not task.done()

    async def cancel(self, run_id: str) -> Run:
        run = await self.store.get_run(run_id)
        if run is None:
            raise NotFoundError("run not found")
        if run.status in TERMINAL_STATUSES:
            raise ConflictError(f"run already {run.status}")
        task = self._tasks.get(run_id)
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        else:
            for approval in await self.store.list_approvals(status="pending", run_id=run_id):
                await self.store.resolve_approval(approval.id, "rejected", "run cancelled")
            await self.store.update_run(run_id, status="cancelled")
            await self.bus.publish(run_id, "run_cancelled", {"reason": "Cancelled by user"})
        updated = await self.store.get_run(run_id)
        assert updated is not None
        return updated

    async def decide(
        self,
        approval_id: str,
        decision: str,
        note: str = "",
        *,
        project_id: str | None = None,
        actor_id: str = "system",
        actor_role: str = "approver",
    ) -> ApprovalRequest:
        approval = await self.store.get_approval(approval_id)
        if approval is None:
            raise NotFoundError("approval not found")
        run = await self.store.get_run(approval.run_id)
        if project_id is not None and (run is None or project_id != run.project_id):
            raise NotFoundError("approval not found")
        if run is None or run.status != "awaiting_approval":
            raise ConflictError("run is not awaiting approval")
        status = "approved" if decision == "approved" else "rejected"
        if not await self.store.resolve_approval(approval_id, status, note):
            raise ConflictError("approval already resolved")
        await record_audit_event(
            self.store,
            action="approval.decided",
            actor_id=actor_id,
            actor_role=actor_role,
            target_type="approval",
            target_id=approval_id,
            project_id=run.project_id,
            outcome="ok",
            details={"decision": status, "action_plugin": approval.action_plugin},
        )
        await self.bus.publish(
            approval.run_id,
            "approval_resolved",
            {
                "approval_id": approval_id,
                "action": approval.action_plugin,
                "decision": status,
                "note": redact_text(note, 300),
            },
        )
        await self.store.update_run(approval.run_id, status="running")
        await self.bus.publish(
            approval.run_id,
            "run_resumed",
            {
                "approval_id": approval_id,
                "message": "Running the approved action"
                if status == "approved"
                else "Continuing without the action",
            },
        )
        self._spawn(
            approval.run_id,
            approval_id,
            user_id=self._user_ids.get(approval.run_id, actor_id or "local"),
        )
        resolved = await self.store.get_approval(approval_id)
        assert resolved is not None
        if status == "rejected":
            self.reflector.submit(self.reflector.on_rejection(run, resolved))
        return resolved

    async def recover(self) -> list[str]:
        """Fail runs that were mid-flight when the process died; paused runs stay resumable."""
        interrupted = await self.store.recover_interrupted_runs()
        for run_id in interrupted:
            await self.store.update_run(
                run_id, status="failed", error="interrupted: server restarted"
            )
            await self.bus.publish(run_id, "run_failed", {"error": "interrupted: server restarted"})
        return interrupted

    async def shutdown(self) -> None:
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await self.reflector.drain()

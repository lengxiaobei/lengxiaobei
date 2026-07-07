"""Background task queue and runtime scheduler.

参考来源：
- OpenHuman：周期同步外部数据源。
- Hermes：周期性反思最近轨迹并提炼技能。
"""

from __future__ import annotations

import asyncio
import inspect
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable


def schedule(coro: Awaitable) -> asyncio.Task:
    return asyncio.create_task(coro)


@dataclass
class ScheduledJob:
    id: str
    interval_seconds: int
    func: Callable[[], Any]
    last_run_at: float | None = None
    next_run_at: float | None = None
    status: str = "idle"
    result: Any = None
    error: str | None = None
    task: asyncio.Task | None = field(default=None, repr=False)
    # Optional override for advancing ``next_run_at`` after each run.
    # When set, the scheduler calls ``next_run_calculator(now)`` instead of
    # ``last_run_at + interval_seconds`` to determine the next fire time.
    # Used by cron-expression user jobs that want non-uniform schedules
    # (e.g. "0 9 * * *" — fire at 9am daily, not "every 86400s").
    next_run_calculator: Callable[[float], float] | None = field(default=None, repr=False)


class RuntimeScheduler:
    """Small interval scheduler used by sync and reflection loops."""

    def __init__(self, logger: Any):
        self.logger = logger
        self.jobs: dict[str, ScheduledJob] = {}
        self.running = False

    def add_interval_job(
        self,
        job_id: str,
        interval_seconds: int,
        func: Callable[[], Any],
        *,
        next_run_calculator: Callable[[float], float] | None = None,
        initial_run_at: float | None = None,
    ) -> ScheduledJob:
        """Register a periodic job.

        ``next_run_calculator`` lets the caller supply a custom function
        ``(now: float) -> next_run_at: float`` for non-uniform schedules
        (cron expressions, etc.).  When omitted, the scheduler uses the
        flat ``interval_seconds`` cadence.

        ``initial_run_at`` overrides when the FIRST run fires (the
        calculator can decide that "next" is far in the future, so we
        don't want to wait one full interval to apply it).
        """
        if initial_run_at is None:
            if next_run_calculator is not None:
                try:
                    initial_run_at = next_run_calculator(time.time())
                except Exception:
                    initial_run_at = time.time() + interval_seconds
            else:
                initial_run_at = time.time() + interval_seconds
        job = ScheduledJob(
            job_id,
            interval_seconds,
            func,
            next_run_at=initial_run_at,
            next_run_calculator=next_run_calculator,
        )
        self.jobs[job_id] = job
        if self.running:
            self._start_job(job)
        return job

    def remove_job(self, job_id: str) -> bool:
        """Cancel and forget a scheduled job. Returns True if it existed."""
        job = self.jobs.pop(job_id, None)
        if job is None:
            return False
        if job.task and not job.task.done():
            job.task.cancel()
        return True

    def has_job(self, job_id: str) -> bool:
        return job_id in self.jobs

    def start(self) -> None:
        self.running = True
        for job in self.jobs.values():
            self._start_job(job)

    async def run_now(self, job_id: str) -> dict[str, Any]:
        job = self.jobs[job_id]
        await self._run_job(job)
        return self.describe_job(job)

    def stop(self) -> None:
        self.running = False
        for job in self.jobs.values():
            if job.task and not job.task.done():
                job.task.cancel()

    def describe(self) -> dict[str, Any]:
        return {job_id: self.describe_job(job) for job_id, job in self.jobs.items()}

    def describe_job(self, job: ScheduledJob) -> dict[str, Any]:
        return {
            "id": job.id,
            "interval_seconds": job.interval_seconds,
            "last_run_at": job.last_run_at,
            "next_run_at": job.next_run_at,
            "status": job.status,
            "result": job.result,
            "error": job.error,
        }

    def _start_job(self, job: ScheduledJob) -> None:
        if job.task and not job.task.done():
            return
        try:
            loop = asyncio.get_running_loop()
            job.task = loop.create_task(self._loop(job))
        except RuntimeError:
            thread = threading.Thread(target=lambda: asyncio.run(self._loop(job)), daemon=True)
            thread.start()

    async def _loop(self, job: ScheduledJob) -> None:
        while self.running:
            now = time.time()
            wait = max(0.0, (job.next_run_at or now) - now)
            await asyncio.sleep(wait)
            if self.running:
                await self._run_job(job)

    async def _run_job(self, job: ScheduledJob) -> None:
        job.status = "running"
        job.error = None
        try:
            result = job.func()
            if inspect.isawaitable(result):
                result = await result
            job.result = result
            job.status = "ok"
        except Exception as exc:
            self.logger.exception("scheduled job failed: %s", job.id)
            job.error = str(exc)
            job.status = "failed"
        finally:
            job.last_run_at = time.time()
            # Custom calculator (e.g. cron expression) takes precedence
            # over the flat interval — its job is to decide "given that
            # we just ran at `last_run_at`, when should we next fire".
            # Calculator failure falls back to interval so a bad cron
            # expr doesn't freeze the schedule.
            if job.next_run_calculator is not None:
                try:
                    job.next_run_at = job.next_run_calculator(job.last_run_at)
                except Exception:
                    self.logger.warning(
                        "next_run_calculator failed for %s; falling back to interval",
                        job.id, exc_info=True,
                    )
                    job.next_run_at = job.last_run_at + job.interval_seconds
            else:
                job.next_run_at = job.last_run_at + job.interval_seconds

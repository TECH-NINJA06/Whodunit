"""Case-generation jobs (spec: POST /cases/generate is an async job; GET /jobs/{id}).

Jobs run as background tasks in the server process, with their status kept in the hot
store (Redis when configured), so progress survives a page reload. The spec suggests Arq;
its worker relies on Unix signal handling that does not work on Windows, and a single
in-process queue is enough until generation needs its own machines.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from whodunit.server.storage import HotStore

Runner = Callable[[dict[str, Any], Callable[[str], Awaitable[None]]], Awaitable[dict[str, Any]]]


class JobQueue:
    def __init__(self, hot: HotStore, runner: Runner, *, max_parallel: int = 1):
        self.hot = hot
        self.runner = runner
        self._gate = asyncio.Semaphore(max_parallel)  # free-tier quotas: one case at a time
        self._tasks: set[asyncio.Task] = set()

    async def submit(self, params: dict[str, Any]) -> str:
        job_id = f"j_{uuid.uuid4().hex[:10]}"
        await self._save(job_id, {"status": "queued", "params": params, "progress": []})
        task = asyncio.create_task(self._run(job_id, params))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return job_id

    async def get(self, job_id: str) -> dict[str, Any] | None:
        return await self.hot.get(f"job:{job_id}")

    async def _save(self, job_id: str, record: dict[str, Any]) -> None:
        record = {**record, "job_id": job_id, "updated": datetime.now(UTC).isoformat()}
        await self.hot.set(f"job:{job_id}", record)

    async def _run(self, job_id: str, params: dict[str, Any]) -> None:
        progress: list[str] = []

        async def report(line: str) -> None:
            progress.append(line)
            await self._save(job_id, {"status": "running", "params": params, "progress": progress})

        async with self._gate:
            await report("started")
            try:
                result = await self.runner(params, report)
                status = "done" if result.get("ok") else "failed"
                await self._save(
                    job_id,
                    {"status": status, "params": params, "progress": progress, "result": result},
                )
            except Exception as exc:  # a job must never take the server down
                await self._save(
                    job_id,
                    {"status": "failed", "params": params, "progress": progress,
                     "result": {"ok": False, "error": f"{type(exc).__name__}: {exc}"}},
                )  # fmt: skip

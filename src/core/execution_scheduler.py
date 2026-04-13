"""Executable plan scheduler with lightweight DAG handling and task persistence."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from src.core.plan_ir import Plan, PlanTask


@dataclass(slots=True)
class SchedulerResult:
    task_graph: dict[str, Any]
    results: list[dict[str, Any]]
    flag: str = ""
    flags: list[str] | None = None


class ExecutionScheduler:
    def __init__(self, *, max_concurrency: dict[str, int] | None = None) -> None:
        self.max_concurrency = {
            "global": max(1, int((max_concurrency or {}).get("global") or 3)),
            "recon": max(1, int((max_concurrency or {}).get("recon") or 2)),
            "exploit": max(1, int((max_concurrency or {}).get("exploit") or 2)),
        }

    async def run_plan(
        self,
        plan: Plan,
        *,
        execute_task: Callable[[PlanTask], Awaitable[dict[str, Any]]],
        on_graph_update: Callable[[dict[str, Any]], None] | None = None,
        stop_on_first_flag: bool = True,
    ) -> SchedulerResult:
        task_graph = {
            "plan_id": plan.plan_id,
            "goal": plan.goal,
            "max_concurrency": dict(plan.max_concurrency or self.max_concurrency),
            "tasks": [
                {
                    **task.to_dict(),
                    "status": "pending",
                    "attempts": 0,
                    "result": {},
                }
                for task in plan.tasks
            ],
        }
        results: list[dict[str, Any]] = []
        discovered_flags: list[str] = []
        task_index = {task["id"]: task for task in task_graph["tasks"]}
        global_semaphore = asyncio.Semaphore(int((plan.max_concurrency or {}).get("global") or self.max_concurrency["global"]))
        stage_semaphores = {
            "recon": asyncio.Semaphore(int((plan.max_concurrency or {}).get("recon") or self.max_concurrency["recon"])),
            "exploit": asyncio.Semaphore(int((plan.max_concurrency or {}).get("exploit") or self.max_concurrency["exploit"])),
        }

        def _emit_graph() -> None:
            if on_graph_update is not None:
                on_graph_update(task_graph)

        async def _run_single(task: PlanTask) -> dict[str, Any]:
            task_record = task_index[task.id]
            max_attempts = max(1, int(task.retry_policy.max_attempts or 1))
            last_result: dict[str, Any] = {}

            while int(task_record.get("attempts") or 0) < max_attempts:
                task_record["status"] = "running"
                task_record["attempts"] = int(task_record.get("attempts") or 0) + 1
                _emit_graph()
                async with global_semaphore, stage_semaphores["recon" if task.stage == "recon" else "exploit"]:
                    try:
                        result = await execute_task(task)
                    except Exception as exc:
                        result = {"error": f"{type(exc).__name__}: {exc}"}
                if not isinstance(result, dict):
                    result = {"result": result}
                last_result = result
                task_record["result"] = result

                if not bool(result.get("_retry")):
                    break

                task_record["status"] = "retrying"
                task_record["retry_reason"] = str(result.get("_retry_reason") or task.retry_policy.on or "").strip()
                _emit_graph()
                if float(task.retry_policy.backoff_seconds or 0.0) > 0:
                    await asyncio.sleep(float(task.retry_policy.backoff_seconds))

            final_status = str(last_result.get("_task_status") or "").strip().lower()
            if final_status not in {"done", "failed", "skipped", "stalled"}:
                final_status = "failed" if last_result.get("error") else "done"
            task_record["status"] = final_status
            _emit_graph()
            return last_result

        pending = {task.id: task for task in plan.tasks}
        while pending:
            ready = [
                task
                for task in pending.values()
                if all(task_index[dependency]["status"] == "done" for dependency in task.depends_on)
            ]
            if not ready:
                for task_id, task in pending.items():
                    if task_index[task_id]["status"] == "pending":
                        task_index[task_id]["status"] = "blocked"
                _emit_graph()
                break
            current_round = list(ready)
            round_results = await asyncio.gather(*[_run_single(task) for task in current_round])
            for task, result in zip(current_round, round_results):
                pending.pop(task.id, None)
                results.append({"task_id": task.id, "task": task.to_dict(), "result": result})
                result_flags = []
                primary_flag = str(result.get("flag", "")).strip()
                if primary_flag:
                    result_flags.append(primary_flag)
                if isinstance(result.get("flags"), list):
                    result_flags.extend(str(item or "").strip() for item in result.get("flags", []) if str(item or "").strip())
                for flag_value in result_flags:
                    if flag_value and flag_value not in discovered_flags:
                        discovered_flags.append(flag_value)
                if primary_flag and stop_on_first_flag:
                    return SchedulerResult(
                        task_graph=task_graph,
                        results=results,
                        flag=primary_flag,
                        flags=list(discovered_flags),
                    )
        return SchedulerResult(
            task_graph=task_graph,
            results=results,
            flag=discovered_flags[0] if discovered_flags else "",
            flags=list(discovered_flags),
        )

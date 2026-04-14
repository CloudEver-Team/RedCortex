import asyncio
import unittest

from src.core.execution_scheduler import ExecutionScheduler
from src.core.plan_ir import Plan, PlanTask, RetryPolicy


class ExecutionSchedulerRetryTests(unittest.TestCase):
    def test_scheduler_retries_until_worker_stops_requesting_retry(self) -> None:
        task = PlanTask(
            id="retry-task",
            stage="exploit",
            owner="web-vuln-agent",
            description="验证可重试逻辑",
            retry_policy=RetryPolicy(max_attempts=3, on="empty_or_duplicate", backoff_seconds=0.0),
        )
        plan = Plan(plan_id="retry-plan", goal="test retry", tasks=[task])
        scheduler = ExecutionScheduler(max_concurrency={"global": 1, "recon": 1, "exploit": 1})
        call_counter = {"count": 0}

        async def execute_task(_: PlanTask) -> dict:
            call_counter["count"] += 1
            if call_counter["count"] == 1:
                return {
                    "findings": [],
                    "evidence": [],
                    "flag": "",
                    "_retry": True,
                    "_retry_reason": "empty_result",
                    "_task_status": "retrying",
                }
            return {
                "findings": ["获得新证据"],
                "evidence": ["响应差异"],
                "flag": "",
                "_retry": False,
                "_task_status": "done",
            }

        result = asyncio.run(scheduler.run_plan(plan, execute_task=execute_task))
        self.assertEqual(call_counter["count"], 2)
        self.assertEqual(result.task_graph["tasks"][0]["attempts"], 2)
        self.assertEqual(result.task_graph["tasks"][0]["status"], "done")

    def test_scheduler_can_continue_collecting_multiple_flags(self) -> None:
        task_1 = PlanTask(
            id="flag-1",
            stage="exploit",
            owner="web-vuln-agent",
            description="获取第一个 flag",
        )
        task_2 = PlanTask(
            id="flag-2",
            stage="exploit",
            owner="ad-domain-agent",
            description="获取第二个 flag",
        )
        plan = Plan(plan_id="multi-flag-plan", goal="collect flags", tasks=[task_1, task_2])
        scheduler = ExecutionScheduler(max_concurrency={"global": 2, "recon": 1, "exploit": 2})

        async def execute_task(task: PlanTask) -> dict:
            return {
                "findings": [f"completed {task.id}"],
                "evidence": [f"evidence:{task.id}"],
                "flag": f"flag{{{task.id}}}",
                "_retry": False,
                "_task_status": "done",
            }

        result = asyncio.run(scheduler.run_plan(plan, execute_task=execute_task, stop_on_first_flag=False))
        self.assertEqual(len(result.results), 2)
        self.assertEqual(result.flag, "flag{flag-1}")
        self.assertEqual(result.flags, ["flag{flag-1}", "flag{flag-2}"])


if __name__ == "__main__":
    unittest.main()

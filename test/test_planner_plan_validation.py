import asyncio
import unittest

from src.core.orchestration.plan import Plan, validate_planner_plan_payload
from src.core.orchestration.workflow_io import run_path_planning


class FakePlanner:
    def __init__(self, responses: list[str]) -> None:
        self.responses = list(responses)
        self.prompts: list[str] = []

    async def run(self, prompt: str) -> str:
        self.prompts.append(prompt)
        if not self.responses:
            raise AssertionError("planner was called more times than expected")
        return self.responses.pop(0)


class PlannerPlanValidationTests(unittest.TestCase):
    def test_plan_task_does_not_default_owner_to_web_vuln(self) -> None:
        plan = Plan.from_dict({"goal": "test", "tasks": [{"id": "task-1", "stage": "exploit", "description": "do work"}]})

        self.assertEqual(plan.tasks[0].owner, "")

    def test_validation_reports_empty_tasks_and_invalid_owner(self) -> None:
        empty_issues = validate_planner_plan_payload({"goal": "test", "tasks": []}, allowed_owner_names=["recon-agent"])
        self.assertTrue(any("tasks" in issue and "不能为空" in issue for issue in empty_issues))

        owner_issues = validate_planner_plan_payload(
            {
                "goal": "test",
                "tasks": [
                    {
                        "id": "task-1",
                        "stage": "exploit",
                        "owner": "unknown-agent",
                        "description": "do work",
                    }
                ],
            },
            allowed_owner_names=["web-vuln-agent"],
        )
        self.assertTrue(any("unknown-agent" in issue and "允许集合" in issue for issue in owner_issues))

    def test_run_path_planning_asks_planner_to_correct_invalid_plan(self) -> None:
        planner = FakePlanner([
            '{"plan": {"goal": "test", "tasks": []}}',
            """
            {
              "plan": {
                "goal": "test",
                "tasks": [
                  {
                    "id": "recon-login",
                    "stage": "recon",
                    "owner": "recon-agent",
                    "description": "识别登录入口和认证参数。成功标志：确认登录路径、参数和响应差异。"
                  }
                ]
              }
            }
            """,
        ])

        result = asyncio.run(run_path_planning(
            planner,
            "target context",
            allowed_owner_names=["recon-agent", "web-vuln-agent"],
            retry_delay_seconds=0,
        ))

        self.assertEqual(len(planner.prompts), 2)
        self.assertIn("上一次 planner 输出存在结构化格式问题", planner.prompts[1])
        self.assertIn("plan.tasks", planner.prompts[1])
        self.assertEqual(result["plan"]["tasks"][0]["owner"], "recon-agent")


if __name__ == "__main__":
    unittest.main()

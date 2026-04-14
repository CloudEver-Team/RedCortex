import shutil
import tempfile
import unittest
from pathlib import Path

from src.core.action_guard import (
    detect_repeated_result,
    record_task_attempt,
    reject_task_strategy,
    should_skip_task,
)
from src.core.memory_store import MemoryStore
from src.core.plan_ir import PlanTask


class ActionGuardTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.mkdtemp(prefix="action-guard-")
        self.store = MemoryStore(Path(self.temp_dir) / "state")
        self.task = PlanTask(
            id="scene-user-admin-idor",
            stage="exploit",
            owner="api-auth-logic-agent",
            description="目标对象: /api/orders/{id}\n执行动作: 验证 IDOR。",
            strategy="idor_matrix",
            branch_id="orders",
            depends_on=[],
            inputs={"node_id": "target-01", "url": "http://example.com/api/orders/1"},
            session_key="browser:target-01:orders",
        )

    def tearDown(self) -> None:
        shutil.rmtree(self.temp_dir)

    def test_equivalent_task_is_skipped_after_two_attempts(self) -> None:
        first = should_skip_task(self.store, self.task)
        self.assertFalse(first["skip"])

        result = {"findings": ["无越权"], "evidence": ["200 but same user data"], "flag": ""}
        record_task_attempt(self.store, self.task, result, status="done")
        second = should_skip_task(self.store, self.task)
        self.assertFalse(second["skip"])

        record_task_attempt(self.store, self.task, result, status="done")
        third = should_skip_task(self.store, self.task)
        self.assertTrue(third["skip"])
        self.assertGreaterEqual(third["repeat_count"], 2)

    def test_repeated_result_creates_stall_and_context_sections(self) -> None:
        result = {"findings": ["无越权"], "evidence": ["200 but same user data"], "flag": ""}
        for _ in range(3):
            record_task_attempt(self.store, self.task, result, status="done")

        stalled = detect_repeated_result(self.store, self.task, result)
        self.assertTrue(stalled["stalled"])
        self.assertTrue(self.store.load_stalls(limit=1))

        reject_task_strategy(self.store, self.task, reason="IDOR 路线连续无进展")
        prompt_context = self.store.build_prompt_context()
        self.assertIn("[Recent Actions]", prompt_context)


if __name__ == "__main__":
    unittest.main()

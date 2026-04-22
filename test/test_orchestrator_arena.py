import tempfile
import unittest
from pathlib import Path

from src.core.orchestration.orchestrator import SystemOrchestrator


class OrchestratorArenaTests(unittest.TestCase):
    def test_node_files_are_created_under_nodes_directory(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            orchestrator = SystemOrchestrator(
                files_dir=root / "files",
                runtime_dir=root / "runtime",
            )

            orchestrator._ensure_target_files("http://127.0.0.1:8080")
            target_node = root / "files" / "nodes" / "target-01.md"
            self.assertTrue(target_node.exists())
            self.assertFalse((root / "files" / "target-01.md").exists())

            orchestrator._append_incremental_updates(
                "web-vuln-agent",
                {
                    "save_to_nodes": [
                        {
                            "node_id": "target-01",
                            "exploitation_results": ["flag: flag{node_path_ok}"],
                        }
                    ],
                },
            )
            self.assertEqual(orchestrator.memory_store.load_flags(), ["flag{node_path_ok}"])

    def test_explicit_expected_flag_count_controls_success_threshold(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            orchestrator = SystemOrchestrator(
                files_dir=root / "files",
                runtime_dir=root / "runtime",
                expected_flag_count=3,
                stop_on_first_flag=False,
            )
            orchestrator.memory_store.load_flags = lambda: ["flag{1}"]  # type: ignore[method-assign]
            report = orchestrator._build_report(orchestrator.workflow_id)
            finalized = orchestrator._finalize_report(report)
            self.assertFalse(finalized["success"])
            self.assertEqual(finalized["completion_reason"], "need_more_flags")

            orchestrator.memory_store.load_flags = lambda: ["flag{1}", "flag{2}", "flag{3}"]  # type: ignore[method-assign]
            report = orchestrator._build_report(orchestrator.workflow_id)
            finalized = orchestrator._finalize_report(report)
            self.assertTrue(finalized["success"])
            self.assertEqual(finalized["completion_reason"], "expected_flag_count_reached")


if __name__ == "__main__":
    unittest.main()

import unittest
from unittest.mock import patch

from src.core.runtime.system_health import collect_system_health, summarize_failed_checks


class SystemHealthTests(unittest.TestCase):
    def test_collect_system_health_returns_expected_shape(self) -> None:
        health = collect_system_health()
        self.assertIn("status", health)
        self.assertIn("checks", health)
        self.assertIn("failed_checks", health)
        self.assertIn("toolset_root", health["checks"])
        self.assertIn("toolset_terminal", health["checks"])
        self.assertIn("toolset_pentest_http", health["checks"])

    def test_summarize_failed_checks_includes_details(self) -> None:
        health = {
            "failed_checks": ["toolset_terminal"],
            "checks": {
                "toolset_terminal": {
                    "ok": False,
                    "detail": "ModuleNotFoundError: No module named 'libtmux'",
                }
            },
        }
        summary = summarize_failed_checks(health)
        self.assertIn("toolset_terminal", summary)
        self.assertIn("libtmux", summary)

    def test_collect_system_health_marks_error_when_terminal_probe_fails(self) -> None:
        with patch("src.core.runtime.system_health._load_toolset_attr", side_effect=ModuleNotFoundError("libtmux")):
            health = collect_system_health()
        self.assertEqual(health["status"], "error")
        self.assertIn("toolset_terminal", health["failed_checks"])


if __name__ == "__main__":
    unittest.main()

import unittest

from service.python_executor_mcp import _normalize_sandbox_environment


class PythonExecutorMCPTests(unittest.TestCase):
    def test_sandbox_environment_accepts_only_sandbox_keys(self) -> None:
        env = _normalize_sandbox_environment({
            "SANDBOX_TOOL_PROFILE": "web_specialist",
            "SANDBOX_ALLOWED_CAPABILITIES": "http_ops,scan_ops",
            "PYTHONPATH": "/tmp/unsafe",
            "bad-key": "ignored",
        })

        self.assertEqual(env["SANDBOX_TOOL_PROFILE"], "web_specialist")
        self.assertEqual(env["SANDBOX_ALLOWED_CAPABILITIES"], "http_ops,scan_ops")
        self.assertNotIn("PYTHONPATH", env)
        self.assertNotIn("bad-key", env)

    def test_sandbox_environment_ignores_non_dict_payload(self) -> None:
        self.assertEqual(_normalize_sandbox_environment("SANDBOX_TOOL_PROFILE=x"), {})


if __name__ == "__main__":
    unittest.main()

import os
import unittest
from unittest.mock import patch

from toolset.src.toolset._runtime import capability_allowed, require_capability, require_terminal


class ToolsetRuntimeACLTests(unittest.TestCase):
    def test_capability_allowed_defaults_to_false_without_profile(self) -> None:
        with patch.dict(os.environ, {}, clear=False):
            self.assertFalse(capability_allowed("http_ops"))

    def test_capability_acl_blocks_missing_capability(self) -> None:
        with patch.dict(
            os.environ,
            {
                "SANDBOX_TOOL_PROFILE": "recon_light",
                "SANDBOX_ALLOWED_CAPABILITIES": "http_ops,scan_ops",
            },
            clear=False,
        ):
            require_capability("http_ops", "http helper")
            with self.assertRaises(PermissionError):
                require_capability("ad_ops", "ad helper")

    def test_terminal_acl_respects_env_flags(self) -> None:
        with patch.dict(
            os.environ,
            {
                "SANDBOX_TOOL_PROFILE": "payload_specialist",
                "SANDBOX_ALLOW_TERMINAL": "1",
            },
            clear=False,
        ):
            require_terminal("terminal")


if __name__ == "__main__":
    unittest.main()

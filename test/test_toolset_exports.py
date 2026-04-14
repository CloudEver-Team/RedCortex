import unittest

import toolset


class ToolsetExportTests(unittest.TestCase):
    def test_root_toolset_exports_active_namespaces(self) -> None:
        self.assertIn("terminal", toolset.__all__)
        self.assertIn("pentest", toolset.__all__)
        self.assertNotIn("note", toolset.__all__)


if __name__ == "__main__":
    unittest.main()

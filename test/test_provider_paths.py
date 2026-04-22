import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.integrations.providers._paths import (
    PROJECT_ROOT,
    ensure_import_path,
    ensure_project_namespace_path,
    resolve_provider_root,
)


class ProviderPathResolutionTests(unittest.TestCase):
    def test_env_override_takes_precedence(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            custom_root = Path(temp_dir)
            with patch.dict(os.environ, {"TEST_PROVIDER_ROOT": str(custom_root)}, clear=False):
                resolved = resolve_provider_root(
                    env_var="TEST_PROVIDER_ROOT",
                    relative_path="missing/provider",
                    provider_label="test provider",
                )
        self.assertEqual(resolved, custom_root)

    def test_project_relative_fallback_is_used(self) -> None:
        with patch.dict(os.environ, {"TEST_PROVIDER_ROOT": ""}, clear=False):
            resolved = resolve_provider_root(
                env_var="TEST_PROVIDER_ROOT",
                relative_path="toolset",
                provider_label="test provider",
            )
        self.assertEqual(resolved, PROJECT_ROOT / "toolset")

    def test_missing_provider_root_raises_clear_error(self) -> None:
        with patch.dict(os.environ, {"TEST_PROVIDER_ROOT": ""}, clear=False):
            with self.assertRaises(FileNotFoundError) as ctx:
                resolve_provider_root(
                    env_var="TEST_PROVIDER_ROOT",
                    relative_path="definitely/not/here",
                    provider_label="test provider",
                )
        self.assertIn("TEST_PROVIDER_ROOT", str(ctx.exception))
        self.assertIn("test provider root not found", str(ctx.exception))

    def test_ensure_import_path_adds_path_once(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            custom_root = Path(temp_dir)
            original_sys_path = list(sys.path)
            try:
                ensure_import_path(custom_root)
                ensure_import_path(custom_root)
                self.assertEqual(sys.path.count(str(custom_root)), 1)
            finally:
                sys.path[:] = original_sys_path

    def test_ensure_project_namespace_path_adds_project_parent_once(self) -> None:
        original_sys_path = list(sys.path)
        try:
            ensure_project_namespace_path()
            ensure_project_namespace_path()
            self.assertEqual(sys.path.count(str(PROJECT_ROOT.parent)), 1)
        finally:
            sys.path[:] = original_sys_path


if __name__ == "__main__":
    unittest.main()

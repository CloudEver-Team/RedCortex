import tempfile
import unittest
from pathlib import Path

from src.web.file_access import is_path_within_roots, read_trusted_text_file


class WebFileAccessTests(unittest.TestCase):
    def test_reads_file_inside_trusted_root(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir).resolve()
            target = root / "logs" / "system.log"
            target.parent.mkdir()
            target.write_text("ok", encoding="utf-8")

            resolved, content = read_trusted_text_file(target, (root,))

        self.assertEqual(resolved, target)
        self.assertEqual(content, "ok")

    def test_rejects_file_outside_trusted_root(self) -> None:
        with tempfile.TemporaryDirectory() as trusted_dir, tempfile.TemporaryDirectory() as other_dir:
            root = Path(trusted_dir).resolve()
            outside = Path(other_dir).resolve() / "secret.txt"
            outside.write_text("nope", encoding="utf-8")

            self.assertFalse(is_path_within_roots(outside, (root,)))
            with self.assertRaises(PermissionError):
                read_trusted_text_file(outside, (root,))


if __name__ == "__main__":
    unittest.main()

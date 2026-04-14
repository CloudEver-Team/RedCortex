import tempfile
import unittest
from pathlib import Path

from src.agents.prompt_loader import render_runtime_prompt


class PromptLoaderTests(unittest.TestCase):
    def test_optional_arena_role_guidance_defaults_to_empty_string(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            template = Path(temp_dir) / "system_prompt.md"
            template.write_text(
                "统一场景要求：\n{{arena_guidance}}\n\n赛区角色附加要求：\n{{arena_role_guidance}}\n",
                encoding="utf-8",
            )

            rendered = render_runtime_prompt(
                template,
                {
                    "arena_guidance": "统一约束",
                },
            )

            self.assertIn("统一约束", rendered)
            self.assertNotIn("{{arena_role_guidance}}", rendered)

    def test_unknown_missing_variable_still_raises_key_error(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            template = Path(temp_dir) / "system_prompt.md"
            template.write_text("{{arena_guidance}}\n{{topology_file}}\n", encoding="utf-8")

            with self.assertRaises(KeyError):
                render_runtime_prompt(
                    template,
                    {
                        "arena_guidance": "统一约束",
                    },
                )


if __name__ == "__main__":
    unittest.main()

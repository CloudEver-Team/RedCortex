from __future__ import annotations

import re
from pathlib import Path
from typing import Any


_PLACEHOLDER_PATTERN = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")


def render_runtime_prompt(template_file: str | Path, **variables: Any) -> str:
    prompt_path = Path(template_file)
    if not prompt_path.is_file():
        raise FileNotFoundError(f"prompt template not found: {prompt_path}")

    replacements = {key: str(value) for key, value in variables.items()}
    template = prompt_path.read_text(encoding="utf-8")

    def replace_placeholder(match: re.Match[str]) -> str:
        key = match.group(1)
        if key not in replacements:
            raise KeyError(
                f"missing prompt variable '{key}' for template: {prompt_path}"
            )
        return replacements[key]

    return _PLACEHOLDER_PATTERN.sub(replace_placeholder, template).strip()

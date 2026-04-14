"""提示词模板渲染工具：读取模板文件，按变量字典严格替换 {{key}} 占位符。"""

from __future__ import annotations

import re
from pathlib import Path

OPTIONAL_PROMPT_VARIABLE_DEFAULTS = {
    "arena_role_guidance": "",
}


def replace_placeholder(text: str, key: str, value: str) -> str:
    """将文本中所有 ``{{key}}`` 替换为 value。"""
    return text.replace("{{" + key + "}}", value)


def render_runtime_prompt(
    template_path: str | Path,
    variables: dict[str, str],
) -> str:
    """读取模板文件并替换所有 ``{{key}}`` 占位符。

    Args:
        template_path: 模板文件路径。
        variables: 占位符名称到替换值的映射。

    Raises:
        KeyError: 模板中存在 variables 未提供的占位符时抛出，
            错误消息包含缺失变量名和模板路径，便于排查。
    """
    path = Path(template_path)
    text = path.read_text(encoding="utf-8")
    resolved_variables = {
        **OPTIONAL_PROMPT_VARIABLE_DEFAULTS,
        **variables,
    }

    # 找出模板内所有 {{key}} 占位符（去重保持顺序）
    keys = list(dict.fromkeys(re.findall(r"\{\{(\w+)\}\}", text)))

    for key in keys:
        if key not in resolved_variables:
            raise KeyError(
                f"missing prompt variable '{key}' for template: {path}"
            )
        text = replace_placeholder(text, key, str(resolved_variables[key]))

    return text.strip()

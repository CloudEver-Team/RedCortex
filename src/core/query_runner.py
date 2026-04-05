"""Claude SDK 流式消息日志格式化工具：写 agent_output.log 并同步推送到前端事件流。"""

from __future__ import annotations

import json
import logging
from typing import Any

from src.core.run_events import emit_agent_output

agent_output_logger = logging.getLogger("agent_output")
# 这些字段通常包含命令、脚本或多行输出，日志里强制按块状格式展开更容易读。
BLOCK_STYLE_FIELDS = {"code", "script", "command", "stdout", "stderr", "output"}
# 这些字段是 agent 原始文本，尽量原样保留，避免把 JSON 字符串意外展开成字段格式。
RAW_STRING_FIELDS = {"text", "thinking", "content", "message"}


def _indent_text(text: str, indent: int) -> str:
    """给多行文本统一加缩进，用于把嵌套字段渲染成层次化日志块。"""
    prefix = " " * indent
    return "\n".join(
        f"{prefix}{line}" if line else ""
        for line in text.splitlines()
    )


def _parse_json_container_string(text: str) -> Any:
    """如果字符串本身是 JSON 对象/数组，就先解析成容器再递归 pretty-print。"""
    stripped = text.strip()
    if not stripped:
        return text
    if stripped[0] not in "[{" or stripped[-1] not in "]}":
        return text

    try:
        parsed = json.loads(stripped)
    except json.JSONDecodeError:
        # 普通文本或非完整 JSON 直接原样返回，不强行解释。
        return text

    if isinstance(parsed, (dict, list)):
        return parsed
    return text


def pretty(obj: Any, indent: int = 0) -> str:
    """递归格式化任意对象，兼容普通标量、dict/list、pydantic 对象和兜底 repr。"""
    if isinstance(obj, str):
        parsed = _parse_json_container_string(obj)
        if parsed is not obj:
            return pretty(parsed, indent=indent)
        return obj
    if obj is None or isinstance(obj, (bool, int, float)):
        return json.dumps(obj, ensure_ascii=False)
    if isinstance(obj, dict):
        if not obj:
            return "{}"
        # dict 逐字段展开，方便前端和人工按字段名快速扫日志。
        return "\n".join(
            _format_field_line(str(field_name), field_value, indent=indent)
            for field_name, field_value in obj.items()
        )
    if isinstance(obj, list):
        if not obj:
            return "[]"
        # list 按 #1/#2 编号输出，避免长数组缺少视觉锚点。
        return "\n".join(
            _format_field_line(f"#{index}", item, indent=indent)
            for index, item in enumerate(obj, start=1)
        )
    try:
        return json.dumps(obj, ensure_ascii=False, indent=2, default=str)
    except Exception:
        return repr(obj)


def _object_fields(obj: Any) -> list[tuple[str, Any]]:
    """尽量从 dict、pydantic 模型或普通 Python 对象中提取可展示字段。"""
    if obj is None:
        return []

    if isinstance(obj, dict):
        return list(obj.items())

    model_dump = getattr(obj, "model_dump", None)
    if callable(model_dump):
        try:
            dumped = model_dump()
        except Exception:
            dumped = None
        if isinstance(dumped, dict):
            return list(dumped.items())

    # 兜底走 vars()，把普通对象实例的 __dict__ 也展开成字段列表。
    try:
        return list(vars(obj).items())
    except TypeError:
        pass

    return []


def _format_field_line(field_name: str, value: Any, indent: int = 0) -> str:
    """把一个字段渲染成单行 `name=value` 或多行缩进块。"""
    if field_name in RAW_STRING_FIELDS and isinstance(value, str):
        rendered = value
    else:
        rendered = pretty(value, indent=indent + 2)
    prefix = " " * indent
    if "\n" in rendered or field_name in BLOCK_STYLE_FIELDS:
        return f"{prefix}[{field_name}] =\n{_indent_text(rendered, indent + 2)}"
    return f"{prefix}[{field_name}] = {rendered}"


def _format_block(block: Any, index: int) -> str:
    """格式化 message.content 里的单个 block，保留 block 序号和字段明细。"""
    lines = [f"block #{index}"]
    block_fields = _object_fields(block)
    if block_fields:
        for field_name, value in block_fields:
            lines.append(_format_field_line(field_name, value))
    else:
        lines.append(_format_field_line("value", block))
    return "\n".join(lines)


def _format_content_blocks(content: Any) -> str:
    """把 content block 列表展开成多个分段；非列表则直接走 pretty()。"""
    if not isinstance(content, list):
        return pretty(content)
    return "\n\n".join(
        _format_block(block, index)
        for index, block in enumerate(content, start=1)
    )


def _format_message_fields(agent_name: str, message: Any) -> str:
    """把一条 Claude SDK message 渲染成带 agent 名称、message 类型和字段明细的日志块。"""
    lines: list[str] = [
        "-" * 80,
        _format_field_line("agent_name", agent_name),
    ]
    lines.append(_format_field_line("message_type", type(message).__name__))

    message_fields = _object_fields(message)
    if not message_fields:
        lines.append(_format_field_line("message", message))
        return "\n".join(lines)

    for field_name, value in message_fields:
        if field_name == "content" and isinstance(value, list):
            # content 列表单独格式化成 block 结构，便于查看工具调用和文本块顺序。
            lines.append(_format_field_line(field_name, _format_content_blocks(value)))
        else:
            lines.append(_format_field_line(field_name, value))

    return "\n".join(lines)

def log_agent_message(agent_name: str, message: Any) -> None:
    """格式化并写入 agent 输出日志；同一份文本也作为 agent_output 事件推给当前 run。"""
    try:
        rendered = _format_message_fields(agent_name, message)
    except Exception:
        # 日志渲染失败时降级成最小可读格式，不能让日志格式化异常反向打断主流程。
        rendered = "\n".join(
            [
                "-" * 80,
                _format_field_line("agent_name", agent_name),
                _format_field_line("message_type", type(message).__name__),
                _format_field_line("message", message),
            ]
        )
    agent_output_logger.info(rendered)
    emit_agent_output(agent_name, rendered)

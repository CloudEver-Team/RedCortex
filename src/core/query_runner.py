"""Helpers for logging Claude query stream messages."""

from __future__ import annotations

import json
import logging
from typing import Any

from src.core.run_events import emit_agent_output

agent_output_logger = logging.getLogger("agent_output")

def pretty(obj: Any) -> str:
    if isinstance(obj, str):
        return obj
    try:
        return json.dumps(obj, ensure_ascii=False, indent=2, default=str)
    except Exception:
        return repr(obj)


def _object_fields(obj: Any) -> list[tuple[str, Any]]:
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

    try:
        return list(vars(obj).items())
    except TypeError:
        pass

    return []


def _format_field_line(field_name: str, value: Any) -> str:
    rendered = pretty(value)
    if "\n" in rendered:
        return f"[{field_name}] =\n{rendered}"
    return f"[{field_name}] ={rendered}"


def _format_block(block: Any, index: int) -> str:
    lines = [f"block #{index}"]
    block_fields = _object_fields(block)
    if block_fields:
        for field_name, value in block_fields:
            lines.append(_format_field_line(field_name, value))
    else:
        lines.append(_format_field_line("value", block))
    return "\n".join(lines)


def _format_content_blocks(content: Any) -> str:
    if not isinstance(content, list):
        return pretty(content)
    return "\n\n".join(
        _format_block(block, index)
        for index, block in enumerate(content, start=1)
    )


def _format_message_fields(agent_name: str, message: Any) -> str:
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
            lines.append(_format_field_line(field_name, _format_content_blocks(value)))
        else:
            lines.append(_format_field_line(field_name, value))

    return "\n".join(lines)

def log_agent_message(agent_name: str, message: Any) -> None:
    try:
        rendered = _format_message_fields(agent_name, message)
    except Exception:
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

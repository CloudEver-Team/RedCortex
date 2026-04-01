"""Helpers for logging Claude query stream messages."""

from __future__ import annotations

import json
import logging
from typing import Any

agent_output_logger = logging.getLogger("agent_output")
DEFAULT_QUERY_TOOLS = {"type": "preset", "preset": "claude_code"}

try:
    from claude_agent_sdk import AssistantMessage, ResultMessage, SystemMessage, TextBlock, UserMessage
except ImportError:  # pragma: no cover - optional runtime dependency
    AssistantMessage = ResultMessage = SystemMessage = TextBlock = UserMessage = None


def pretty(obj: Any) -> str:
    try:
        return json.dumps(obj, ensure_ascii=False, indent=2, default=str)
    except Exception:
        return str(obj)


def extract_text_blocks(message: Any) -> str:
    if AssistantMessage is None or TextBlock is None:
        return ""
    if not isinstance(message, AssistantMessage):
        return ""
    return "".join(
        block.text
        for block in getattr(message, "content", [])
        if isinstance(block, TextBlock)
    )


def log_agent_message(agent_id: str, message: Any) -> None:
    lines = [
        "-" * 80,
        f"[AGENT ID] {agent_id}",
        f"[STREAM MESSAGE TYPE] {type(message).__name__}",
    ]

    if AssistantMessage is not None and isinstance(message, AssistantMessage):
        lines.append(f"model: {getattr(message, 'model', None)}")
        lines.append(f"usage: {pretty(getattr(message, 'usage', None))}")
        text = extract_text_blocks(message)
        if text:
            lines.append("text:")
            lines.append(text)
        lines.append("raw content:")
        lines.append(pretty(getattr(message, "content", None)))
    elif ResultMessage is not None and isinstance(message, ResultMessage):
        lines.append(f"subtype: {getattr(message, 'subtype', None)}")
        lines.append(f"duration_api_ms: {getattr(message, 'duration_api_ms', None)}")
        lines.append(f"duration_ms: {getattr(message, 'duration_ms', None)}")
        lines.append(f"num_turns: {getattr(message, 'num_turns', None)}")
        lines.append(f"total_cost_usd: {getattr(message, 'total_cost_usd', None)}")
        lines.append(f"usage: {pretty(getattr(message, 'usage', None))}")
        lines.append(f"result: {pretty(getattr(message, 'result', None))}")
    elif SystemMessage is not None and isinstance(message, SystemMessage):
        lines.append(pretty(message))
    elif UserMessage is not None and isinstance(message, UserMessage):
        lines.append(pretty(message))
    else:
        lines.append(pretty(message))

    agent_output_logger.info("\n".join(lines))


def log_agent_output(agent_id: str, response_text: str) -> None:
    agent_output_logger.info(
        json.dumps(
            {
                "agent_id": agent_id,
                "output": response_text,
            },
            ensure_ascii=False,
        )
    )

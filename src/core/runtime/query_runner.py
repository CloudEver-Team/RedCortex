"""Generic agent log rendering helpers for the workflow runtime."""

from __future__ import annotations

import json
import logging
from typing import Any

from src.core.state.run_events import emit_agent_output

agent_output_logger = logging.getLogger("agent_output")
BLOCK_STYLE_FIELDS = {"payload", "meta", "code", "script", "command", "stdout", "stderr", "output"}
RAW_STRING_FIELDS = {"text", "thinking", "content", "message", "summary", "payload"}


def _indent_text(text: str, indent: int) -> str:
    prefix = " " * indent
    return "\n".join(f"{prefix}{line}" if line else "" for line in text.splitlines())


def _parse_json_container_string(text: str) -> Any:
    stripped = text.strip()
    if not stripped:
        return text
    if stripped[0] not in "[{" or stripped[-1] not in "]}":
        return text
    try:
        parsed = json.loads(stripped)
    except json.JSONDecodeError:
        return text
    return parsed if isinstance(parsed, (dict, list)) else text


def pretty(obj: Any, indent: int = 0) -> str:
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
        return "\n".join(
            _format_field_line(str(field_name), field_value, indent=indent)
            for field_name, field_value in obj.items()
        )
    if isinstance(obj, list):
        if not obj:
            return "[]"
        return "\n".join(
            _format_field_line(f"#{index}", item, indent=indent)
            for index, item in enumerate(obj, start=1)
        )
    try:
        return json.dumps(obj, ensure_ascii=False, indent=2, default=str)
    except Exception:
        return repr(obj)


def _format_field_line(field_name: str, value: Any, indent: int = 0) -> str:
    if field_name in RAW_STRING_FIELDS and isinstance(value, str):
        rendered = value
    else:
        rendered = pretty(value, indent=indent + 2)
    prefix = " " * indent
    if "\n" in rendered or field_name in BLOCK_STYLE_FIELDS:
        return f"{prefix}[{field_name}] =\n{_indent_text(rendered, indent + 2)}"
    return f"{prefix}[{field_name}] = {rendered}"


def render_agent_event(
    agent_name: str,
    event: str,
    *,
    summary: str = "",
    payload: Any = None,
    meta: dict[str, Any] | None = None,
) -> str:
    lines: list[str] = [
        "-" * 80,
        _format_field_line("agent_name", agent_name),
        _format_field_line("log_type", "agent_event"),
        _format_field_line("event", event),
    ]
    if summary.strip():
        lines.append(_format_field_line("summary", summary.strip()))
    if meta:
        lines.append(_format_field_line("meta", meta))
    if payload not in (None, ""):
        lines.append(_format_field_line("payload", payload))
    return "\n".join(lines)


# ── Structured payload safety limits ──────────────────────────────
_SAFE_MAX_STR = 4_000        # max chars per string value in structured payload
_SAFE_MAX_LIST_ITEMS = 30    # max items when serializing a list
_SAFE_MAX_DEPTH = 8          # max nesting depth


def _safe_serialize(obj: Any, *, _depth: int = 0) -> Any:
    """Recursively sanitize *obj* for JSON-safe SSE transmission.

    Truncates long strings, caps list length, and limits nesting depth
    to keep the structured payload small enough for SSE without losing
    key information.
    """
    if _depth > _SAFE_MAX_DEPTH:
        return "<nested>" if obj is not None else None
    if obj is None or isinstance(obj, (bool, int, float)):
        return obj
    if isinstance(obj, str):
        if len(obj) <= _SAFE_MAX_STR:
            return obj
        return obj[:_SAFE_MAX_STR] + f"... [{len(obj) - _SAFE_MAX_STR} chars truncated]"
    if isinstance(obj, dict):
        return {
            str(k): _safe_serialize(v, _depth=_depth + 1)
            for k, v in obj.items()
        }
    if isinstance(obj, (list, tuple)):
        items = list(obj)
        truncated = len(items) > _SAFE_MAX_LIST_ITEMS
        result = [_safe_serialize(v, _depth=_depth + 1) for v in items[:_SAFE_MAX_LIST_ITEMS]]
        if truncated:
            result.append(f"... [{len(items) - _SAFE_MAX_LIST_ITEMS} more items]")
        return result
    # Fallback: convert to string then truncate
    try:
        s = json.dumps(obj, ensure_ascii=False, default=str)
    except Exception:
        s = repr(obj)
    return _safe_serialize(s, _depth=_depth)


def log_agent_event(
    agent_name: str,
    event: str,
    *,
    summary: str = "",
    payload: Any = None,
    meta: dict[str, Any] | None = None,
) -> None:
    rendered = render_agent_event(
        agent_name,
        event,
        summary=summary,
        payload=payload,
        meta=meta,
    )
    agent_output_logger.info(rendered)

    structured = {
        "event": event,
        "summary": summary,
    }
    if payload is not None:
        structured["payload"] = _safe_serialize(payload)
    if meta is not None:
        structured["meta"] = _safe_serialize(meta)

    emit_agent_output(agent_name, rendered, structured=structured)

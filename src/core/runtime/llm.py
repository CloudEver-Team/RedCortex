"""OpenAI-compatible LLM runtime used by the workflow agents."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import shlex
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable

import httpx

from src.core.config import DEFAULT_MAX_TURNS, SETTINGS, WORKER_API_KEY, WORKER_BASE_URL, WORKER_FORMAT, WORKER_MODEL
from src.core.runtime.query_runner import log_agent_event
from src.core.runtime.repetition_guard import RepetitionGuard
from src.core.state.run_events import CURRENT_RUN_ID, RUN_RESULTS

logger = logging.getLogger(__name__)
REQUEST_TIMEOUT = httpx.Timeout(600.0, connect=30.0)
_RETRY_BACKOFF_BASE = 5       # first retry after 5s
_RETRY_BACKOFF_MAX = 120      # cap at 2 min between retries


class _RetryableAPIError(Exception):
    """Raised for LLM API errors that should trigger automatic retry."""
    pass
DEFAULT_MAX_OUTPUT_TOKENS = 4096
MAX_LOG_CHARS = 8_000
MAX_TOOL_RESULT_CHARS = 16_000
# Per-tool soft limits for smart compression (head + tail + key-lines)
TOOL_OUTPUT_LIMITS: dict[str, int] = {
    "execute_code": 6_000,
    "mcp__sandbox__execute_code": 6_000,
    "knowledge_search": 4_000,
    "rem_status": 4_000,
    "mcp__sandbox__rem_status": 4_000,
    "mcp__sandbox__rem_start_listener": 4_000,
    "mcp__sandbox__rem_start_socks": 4_000,
    "mcp__sandbox__rem_start_port_forward": 4_000,
    "mcp__sandbox__rem_stop": 4_000,
    "mcp__sandbox__rem_stop_all": 4_000,
}
DEFAULT_TOOL_OUTPUT_LIMIT = 8_000
MCP_EXECUTE_CODE_TOOL_NAME = "mcp__sandbox__execute_code"
MCP_KNOWLEDGE_SEARCH_TOOL_NAME = "mcp__sandbox__knowledge_search"
TOOL_NAME_ALIASES: dict[str, str] = {
    "execute_code": MCP_EXECUTE_CODE_TOOL_NAME,
    "knowledge_search": MCP_KNOWLEDGE_SEARCH_TOOL_NAME,
    "rem_start_listener": "mcp__sandbox__rem_start_listener",
    "rem_start_socks": "mcp__sandbox__rem_start_socks",
    "rem_start_port_forward": "mcp__sandbox__rem_start_port_forward",
    "rem_status": "mcp__sandbox__rem_status",
    "rem_stop": "mcp__sandbox__rem_stop",
    "rem_stop_all": "mcp__sandbox__rem_stop_all",
}
TEXT_TOOL_CALL_BLOCK_RE = re.compile(r"\[TOOL_CALL\](?P<body>.*?)\[/TOOL_CALL\]", re.DOTALL)

# Key-line patterns for smart compression — lines matching these are always kept
_KEY_LINE_RES = [
    re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b"),        # IP addresses
    re.compile(r"\d+/(?:tcp|udp)\s+open", re.I),        # nmap open ports
    re.compile(r"flag\{", re.I),                         # flags
    re.compile(r"(?:password|passwd|pwd|pass)\s*[:=]", re.I),
    re.compile(r"(?:username|user|login)\s*[:=]", re.I),
    re.compile(r"(?:token|bearer|api.?key|secret)\s*[:=]", re.I),
    re.compile(r"\b(?:error|exception|traceback|denied|forbidden|unauthorized)\b", re.I),
    re.compile(r"\b(?:vulnerable|injection|xss|sqli|rce|lfi|ssrf)\b", re.I),
    re.compile(r"HTTP/\d\.\d\s+\d{3}"),                 # HTTP status lines
    re.compile(r"-----BEGIN .* KEY-----"),               # Crypto keys
    re.compile(r"\b200\s+OK\b|\b301\b|\b302\b|\b403\b|\b404\b|\b500\b", re.I),
]

# Sliding window constants — loaded from config at import time, with defaults
_ctx = SETTINGS.context_limits
WINDOW_MAX_MESSAGES = _ctx.max_messages
WINDOW_MAX_EST_TOKENS = _ctx.max_estimated_tokens
WINDOW_KEEP_RECENT_TURNS = _ctx.keep_recent_turns
MEMORY_EXPORT_MAX_CHARS = _ctx.memory_export_max_chars
TOKEN_CHARS_PER_TOKEN = 3.5      # rough chars-per-token estimate


def _truncate_text(text: str, limit: int = MAX_LOG_CHARS) -> str:
    value = str(text or "")
    if len(value) <= limit:
        return value
    return f"{value[:limit]}\n... [truncated {len(value) - limit} chars]"


def _stringify_json(value: Any, *, limit: int | None = None) -> str:
    try:
        rendered = json.dumps(value, ensure_ascii=False, indent=2, default=str)
    except TypeError:
        rendered = str(value)
    if limit is not None:
        return _truncate_text(rendered, limit=limit)
    return rendered


def _compress_tool_output(tool_name: str, raw_text: str) -> str:
    """Smart compression: head + tail + key-line extraction.

    Instead of hard-truncating, we keep the first and last portions of the
    output plus any lines that match important patterns (IPs, ports, creds,
    flags, errors).  This preserves critical information even in long outputs.
    """
    limit = TOOL_OUTPUT_LIMITS.get(tool_name, DEFAULT_TOOL_OUTPUT_LIMIT)
    if len(raw_text) <= limit:
        return raw_text

    lines = raw_text.splitlines()
    head_budget = limit * 3 // 8      # ~37.5% for head
    tail_budget = limit * 2 // 8      # ~25% for tail
    key_budget = limit * 3 // 8       # ~37.5% for key lines

    # Collect head lines
    head_lines: list[str] = []
    head_chars = 0
    for line in lines:
        if head_chars + len(line) + 1 > head_budget:
            break
        head_lines.append(line)
        head_chars += len(line) + 1
    head_end_idx = len(head_lines)

    # Collect tail lines
    tail_lines: list[str] = []
    tail_chars = 0
    for line in reversed(lines):
        if tail_chars + len(line) + 1 > tail_budget:
            break
        tail_lines.append(line)
        tail_chars += len(line) + 1
    tail_lines.reverse()
    tail_start_idx = len(lines) - len(tail_lines)

    # Collect key lines from the middle
    middle_start = head_end_idx
    middle_end = tail_start_idx
    key_lines: list[tuple[int, str]] = []
    key_chars = 0
    if middle_start < middle_end:
        for i in range(middle_start, middle_end):
            line = lines[i]
            if any(pat.search(line) for pat in _KEY_LINE_RES):
                if key_chars + len(line) + 1 <= key_budget:
                    key_lines.append((i, line))
                    key_chars += len(line) + 1

    # Assemble
    parts: list[str] = []
    parts.extend(head_lines)
    omitted_total = middle_end - middle_start
    omitted_kept = len(key_lines)
    if key_lines:
        parts.append(f"\n... [{omitted_total - omitted_kept} lines omitted, {omitted_kept} key lines kept] ...")
        for _, line in key_lines:
            parts.append(line)
    elif omitted_total > 0:
        parts.append(f"\n... [{omitted_total} lines omitted] ...")
    parts.extend(tail_lines)

    result = "\n".join(parts)
    # Final safety truncation
    if len(result) > limit + 500:
        result = result[:limit] + f"\n... [truncated to {limit} chars]"
    return result


def _estimate_tokens(text: str) -> int:
    """Rough token estimate: ~3.5 chars per token for mixed CJK/English."""
    return int(len(text) / TOKEN_CHARS_PER_TOKEN)


def _estimate_messages_tokens(messages: list[dict[str, Any]]) -> int:
    total = 0
    for msg in messages:
        content = msg.get("content") or ""
        if isinstance(content, str):
            total += _estimate_tokens(content)
        elif isinstance(content, list):
            for item in content:
                if isinstance(item, dict):
                    total += _estimate_tokens(str(item.get("text", "")))
        # Tool calls
        for tc in msg.get("tool_calls") or []:
            fn = tc.get("function") or {}
            total += _estimate_tokens(str(fn.get("arguments", "")))
    return total


_COMPACTION_SUMMARY_PROMPT = """\
你是一个渗透测试上下文压缩器。请将以下旧对话消息压缩为一份结构化摘要。
保留所有：
- 发现的主机、端口、服务
- 使用过的工具和命令
- 发现的漏洞和攻击面
- 获取到的凭证、token、flag
- 关键错误信息和失败原因
- 当前攻击进展和下一步方向

输出格式：
[已执行操作] ...
[发现] ...
[凭证/Flag] ...
[失败/排除] ...
[当前进展] ...
"""


async def _compact_messages(
    messages: list[dict[str, Any]],
    client: "OpenAICompatibleLLM | AnthropicCompatibleLLM",
    model: str,
    agent_name: str,
) -> list[dict[str, Any]]:
    """Compact old messages via LLM summarization, keeping recent turns intact.

    Returns a new message list: [initial_task, summary_message, ...recent_messages]
    """
    if len(messages) < WINDOW_MAX_MESSAGES and _estimate_messages_tokens(messages) < WINDOW_MAX_EST_TOKENS:
        return messages  # no compaction needed

    # Always keep the first user message (the original task)
    initial_task = messages[0]

    # Find recent turn boundary — keep last N assistant+tool exchanges
    # A "turn" roughly = one assistant message + its tool results + any user reminder
    recent_start = len(messages)
    turns_counted = 0
    i = len(messages) - 1
    while i > 0 and turns_counted < WINDOW_KEEP_RECENT_TURNS:
        if messages[i].get("role") == "assistant":
            turns_counted += 1
        recent_start = i
        i -= 1

    if recent_start <= 1:
        return messages  # not enough to compact

    # Messages to compress: everything between initial_task and recent_start
    old_messages = messages[1:recent_start]
    recent_messages = messages[recent_start:]

    if not old_messages:
        return messages

    # Build text representation of old messages for summarization
    old_text_parts: list[str] = []
    for msg in old_messages:
        role = msg.get("role", "?")
        content = msg.get("content", "")
        if isinstance(content, list):
            content = " ".join(
                str(item.get("text", "")) for item in content if isinstance(item, dict)
            )
        # Truncate very long individual messages
        if len(str(content)) > 2000:
            content = str(content)[:2000] + "..."
        if role == "tool":
            tool_id = msg.get("tool_call_id", "?")
            old_text_parts.append(f"[tool_result:{tool_id}] {content}")
        elif role == "assistant":
            tool_calls = msg.get("tool_calls") or []
            if tool_calls:
                tc_strs = []
                for tc in tool_calls:
                    fn = tc.get("function") or {}
                    args_str = str(fn.get("arguments", ""))[:500]
                    tc_strs.append(f"{fn.get('name', '?')}({args_str})")
                old_text_parts.append(f"[assistant] tool_calls: {'; '.join(tc_strs)}")
            if content:
                old_text_parts.append(f"[assistant] {content}")
        else:
            old_text_parts.append(f"[{role}] {content}")

    old_text = "\n".join(old_text_parts)
    # Cap input to summary LLM
    if len(old_text) > 12_000:
        old_text = old_text[:12_000] + "\n... [截断]"

    try:
        summary_response = await client.create_chat_completion(
            system_prompt=_COMPACTION_SUMMARY_PROMPT,
            messages=[{"role": "user", "content": old_text}],
            max_tokens=1024,
        )
        summary_text = _extract_text_content(summary_response["message"].get("content"))
    except Exception:
        logger.warning("context compaction LLM call failed, falling back to truncation", exc_info=True)
        # Fallback: just take first+last lines of old text
        old_lines = old_text.splitlines()
        summary_text = (
            "[上下文摘要 — 自动截断]\n"
            + "\n".join(old_lines[:20])
            + f"\n... [{len(old_lines) - 40} lines omitted] ...\n"
            + "\n".join(old_lines[-20:])
        )

    compacted = [
        initial_task,
        {
            "role": "user",
            "content": (
                f"[上下文摘要 — 以下是前 {len(old_messages)} 条消息的压缩摘要]\n"
                f"{summary_text}\n"
                "[摘要结束 — 以下是最近的完整对话]"
            ),
        },
        *recent_messages,
    ]

    logger.info(
        "context compacted: %d messages → %d messages (agent=%s, old_tokens≈%d)",
        len(messages), len(compacted), agent_name, _estimate_tokens(old_text),
    )
    return compacted


def _extract_text_content(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                parts.append(str(item.get("text", "")))
            elif item is not None:
                parts.append(_stringify_json(item))
        return "".join(parts)
    if content is None:
        return ""
    return str(content)


def _parse_tool_arguments(arguments: Any) -> dict[str, Any]:
    if isinstance(arguments, dict):
        return arguments
    if isinstance(arguments, str):
        text = arguments.strip()
        if not text:
            return {}
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            return {"raw_arguments": arguments}
        return payload if isinstance(payload, dict) else {"value": payload}
    return {}


def _wrap_shell_command_for_execute_code(command: str) -> str:
    """Convert a raw shell command into execute_code-compatible Python."""
    return "\n".join([
        "import toolset",
        f"_command = {json.dumps(str(command or ''), ensure_ascii=False)}",
        "_session_id = toolset.terminal.new_session()",
        "try:",
        "    _output = toolset.terminal.send_keys(_session_id, _command, enter=True)",
        "    print(_output)",
        "finally:",
        "    try:",
        "        toolset.terminal.kill_session(_session_id)",
        "    except Exception:",
        "        pass",
    ])


def _normalize_execute_code_tool_arguments(arguments: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    normalized = dict(arguments or {})
    meta: dict[str, Any] = {}
    raw_code = str(normalized.get("code") or "").strip()
    raw_command = str(normalized.get("command") or "").strip()
    if not raw_code and raw_command:
        normalized.pop("command", None)
        normalized["code"] = _wrap_shell_command_for_execute_code(raw_command)
        meta["argument_rewrite"] = "command_to_terminal_python"
    return normalized, meta


def _resolve_tool_request(
    tool_name: str,
    arguments: dict[str, Any],
    *,
    available_tools: set[str],
) -> tuple[str, dict[str, Any], dict[str, Any]]:
    requested_tool_name = str(tool_name or "").strip()
    normalized_tool_name = TOOL_NAME_ALIASES.get(requested_tool_name, requested_tool_name)

    resolution_meta: dict[str, Any] = {
        "requested_tool_name": requested_tool_name,
    }
    if normalized_tool_name != requested_tool_name:
        resolution_meta["normalized_tool_name"] = normalized_tool_name
        resolution_meta["alias_applied"] = True

    normalized_arguments = dict(arguments or {})
    if normalized_tool_name == MCP_EXECUTE_CODE_TOOL_NAME and normalized_tool_name in available_tools:
        normalized_arguments, args_meta = _normalize_execute_code_tool_arguments(normalized_arguments)
        resolution_meta.update(args_meta)

    effective_tool_name = (
        normalized_tool_name
        if normalized_tool_name in available_tools
        else requested_tool_name
    )
    return effective_tool_name, normalized_arguments, resolution_meta


def _coerce_textual_tool_argument(value: str) -> Any:
    stripped = str(value).strip()
    if not stripped:
        return ""
    if re.fullmatch(r"-?\d+", stripped):
        return int(stripped)
    if re.fullmatch(r"-?\d+\.\d+", stripped):
        return float(stripped)
    lowered = stripped.lower()
    if lowered == "true":
        return True
    if lowered == "false":
        return False
    if lowered == "null":
        return None
    if stripped[:1] in "[{" and stripped[-1:] in "]}":
        try:
            return json.loads(stripped)
        except json.JSONDecodeError:
            return stripped
    # 文本版 TOOL_CALL 里的代码参数通常会把换行和双引号再转义一层；
    # 这里只做最小解码，避免 `\nimport ...` 被当成字面量传给 execute_code。
    if any(token in stripped for token in ("\\n", "\\r", "\\t", '\\"')):
        stripped = (
            stripped.replace("\\r", "\r")
            .replace("\\n", "\n")
            .replace("\\t", "\t")
            .replace('\\"', '"')
        )
    return stripped


def _parse_textual_tool_arguments(raw_arguments: str) -> dict[str, Any]:
    text = str(raw_arguments or "").strip()
    if not text:
        return {}
    try:
        tokens = shlex.split(text, posix=True)
    except ValueError:
        return {"raw_arguments": text}

    arguments: dict[str, Any] = {}
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if not token.startswith("--"):
            index += 1
            continue
        key = token[2:].strip()
        if not key:
            index += 1
            continue
        if index + 1 < len(tokens) and not tokens[index + 1].startswith("--"):
            arguments[key] = _coerce_textual_tool_argument(tokens[index + 1])
            index += 2
            continue
        arguments[key] = True
        index += 1
    return arguments


def _extract_textual_tool_calls(text: str) -> tuple[str, list[dict[str, Any]]]:
    content = str(text or "")
    if not content.strip():
        return "", []

    recovered_calls: list[dict[str, Any]] = []
    for index, match in enumerate(TEXT_TOOL_CALL_BLOCK_RE.finditer(content), start=1):
        body = match.group("body")
        tool_match = re.search(r'tool\s*=>\s*"(?P<tool_name>[^"]+)"', body)
        if not tool_match:
            continue
        args_match = re.search(r"args\s*=>\s*\{(?P<arguments>.*)", body, flags=re.DOTALL)
        recovered_calls.append(
            {
                "id": f"text_tool_call_{index}",
                "type": "function",
                "function": {
                    "name": tool_match.group("tool_name").strip(),
                    "arguments": _parse_textual_tool_arguments(
                        args_match.group("arguments") if args_match else ""
                    ),
                },
            }
        )

    cleaned_text = TEXT_TOOL_CALL_BLOCK_RE.sub("", content).strip()
    return cleaned_text, recovered_calls


def _normalize_tool_call_for_api(raw_tool_call: dict[str, Any]) -> dict[str, Any]:
    normalized = dict(raw_tool_call or {})
    function_payload = dict(normalized.get("function") or {})
    arguments = function_payload.get("arguments", "")
    if not isinstance(arguments, str):
        try:
            arguments = json.dumps(arguments, ensure_ascii=False)
        except TypeError:
            arguments = str(arguments)
    function_payload["arguments"] = arguments
    normalized["function"] = function_payload
    return normalized


def _normalize_messages_for_api(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    normalized_messages: list[dict[str, Any]] = []
    for message in messages:
        normalized = dict(message)
        if "content" in normalized and normalized["content"] is None:
            normalized["content"] = ""
        raw_tool_calls = normalized.get("tool_calls")
        if isinstance(raw_tool_calls, list):
            normalized["tool_calls"] = [
                _normalize_tool_call_for_api(item)
                for item in raw_tool_calls
                if isinstance(item, dict)
            ]
        normalized_messages.append(normalized)
    return normalized_messages


@dataclass(frozen=True)
class LLMTool:
    """One tool definition exposed to the OpenAI-compatible tool-calling API."""

    name: str
    description: str
    parameters: dict[str, Any]
    handler: Callable[[dict[str, Any]], Awaitable[Any]]

    def as_openai_tool(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }

    def as_anthropic_tool(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": self.parameters,
        }


class OpenAICompatibleLLM:
    """Small wrapper over TokenHub's OpenAI-compatible chat completions API."""

    def __init__(
        self,
        *,
        model: str = WORKER_MODEL,
        api_key: str = WORKER_API_KEY,
        base_url: str = WORKER_BASE_URL,
        max_attempts: int | None = None,
    ) -> None:
        self.model = model
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.max_attempts = max(0, int(max_attempts or 0))

    async def create_chat_completion(
        self,
        *,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[LLMTool] | None = None,
        temperature: float = 0.1,
        max_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS,
    ) -> dict[str, Any]:
        normalized_messages = _normalize_messages_for_api(messages)
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [{"role": "system", "content": system_prompt}, *normalized_messages],
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": False,
        }
        if tools:
            payload["tools"] = [tool.as_openai_tool() for tool in tools]
            payload["tool_choice"] = "auto"

        async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT) as client:
            attempt = 0
            while True:
                attempt += 1
                try:
                    response = await client.post(
                        f"{self.base_url}/chat/completions",
                        headers={
                            "Authorization": f"Bearer {self.api_key}",
                            "Content-Type": "application/json",
                        },
                        json=payload,
                    )
                    if response.status_code >= 500 or response.status_code == 429:
                        raise _RetryableAPIError(f"HTTP {response.status_code}: {_truncate_text(response.text, limit=500)}")
                    if response.is_error:
                        body = _truncate_text(response.text, limit=4000)
                        raise RuntimeError(
                            f"TokenHub chat/completions returned HTTP {response.status_code}: {body}"
                        )
                    data = response.json()
                    choices = data.get("choices") or []
                    if not choices:
                        raise _RetryableAPIError("LLM returned no choices")
                    message = choices[0].get("message")
                    if not isinstance(message, dict):
                        raise _RetryableAPIError("LLM returned an invalid assistant message")
                    return {
                        "message": message,
                        "usage": data.get("usage") or {},
                    }
                except (httpx.ReadTimeout, httpx.ConnectTimeout, httpx.ConnectError, httpx.RemoteProtocolError, _RetryableAPIError, json.JSONDecodeError) as exc:
                    if self.max_attempts and attempt >= self.max_attempts:
                        raise RuntimeError(
                            f"LLM request failed after {attempt} attempt(s): {type(exc).__name__}: {exc}"
                        ) from exc
                    wait = min(_RETRY_BACKOFF_BASE * (2 ** (attempt - 1)), _RETRY_BACKOFF_MAX)
                    logger.warning("LLM request attempt %d failed (%s: %s), retrying in %ds…", attempt, type(exc).__name__, str(exc)[:200], wait)
                    await asyncio.sleep(wait)


class AnthropicCompatibleLLM:
    """Adapter for Anthropic Messages API that exposes the same interface as OpenAICompatibleLLM."""

    ANTHROPIC_VERSION = "2023-06-01"

    def __init__(
        self,
        *,
        model: str = WORKER_MODEL,
        api_key: str = WORKER_API_KEY,
        base_url: str = WORKER_BASE_URL,
        max_attempts: int | None = None,
    ) -> None:
        self.model = model
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.max_attempts = max(0, int(max_attempts or 0))

    # ── Format conversion helpers ──

    @staticmethod
    def _openai_messages_to_anthropic(
        messages: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """Convert OpenAI-format messages to Anthropic format.

        Key differences handled:
        - assistant messages with tool_calls → content blocks with tool_use
        - tool role messages → user messages with tool_result content blocks
        - consecutive tool results are merged into a single user message
        """
        result: list[dict[str, Any]] = []

        for msg in messages:
            role = msg.get("role", "")

            if role == "assistant":
                content_blocks: list[dict[str, Any]] = []
                text = msg.get("content") or ""
                if isinstance(text, str) and text.strip():
                    content_blocks.append({"type": "text", "text": text})
                elif isinstance(text, list):
                    for item in text:
                        if isinstance(item, dict) and item.get("type") == "text":
                            content_blocks.append({"type": "text", "text": item.get("text", "")})

                for tc in msg.get("tool_calls") or []:
                    fn = tc.get("function") or {}
                    args_raw = fn.get("arguments", "{}")
                    if isinstance(args_raw, str):
                        try:
                            args_parsed = json.loads(args_raw)
                        except (json.JSONDecodeError, TypeError):
                            args_parsed = {"raw": args_raw}
                    else:
                        args_parsed = args_raw
                    content_blocks.append({
                        "type": "tool_use",
                        "id": tc.get("id", ""),
                        "name": fn.get("name", ""),
                        "input": args_parsed,
                    })

                if not content_blocks:
                    content_blocks.append({"type": "text", "text": ""})
                result.append({"role": "assistant", "content": content_blocks})

            elif role == "tool":
                tool_result_block = {
                    "type": "tool_result",
                    "tool_use_id": msg.get("tool_call_id", ""),
                    "content": msg.get("content") or "",
                }
                # Merge with previous user message if it contains tool_result blocks
                if result and result[-1].get("role") == "user" and isinstance(result[-1].get("content"), list):
                    last_content = result[-1]["content"]
                    if last_content and isinstance(last_content[0], dict) and last_content[0].get("type") == "tool_result":
                        last_content.append(tool_result_block)
                        continue
                result.append({"role": "user", "content": [tool_result_block]})

            elif role == "user":
                content = msg.get("content", "")
                # Merge consecutive user messages (Anthropic requires alternating roles)
                if result and result[-1].get("role") == "user" and isinstance(result[-1].get("content"), str):
                    result[-1]["content"] += "\n\n" + (content if isinstance(content, str) else str(content))
                else:
                    result.append({"role": "user", "content": content})

            elif role == "system":
                # System messages are handled separately; skip
                continue
            else:
                result.append({"role": role, "content": msg.get("content", "")})

        return result

    @staticmethod
    def _anthropic_response_to_openai(data: dict[str, Any]) -> dict[str, Any]:
        """Convert Anthropic Messages API response to OpenAI-compatible format."""
        content_blocks = data.get("content") or []
        text_parts: list[str] = []
        tool_calls: list[dict[str, Any]] = []

        for block in content_blocks:
            block_type = block.get("type", "")
            if block_type == "text":
                text_parts.append(block.get("text", ""))
            elif block_type == "tool_use":
                tool_calls.append({
                    "id": block.get("id", ""),
                    "type": "function",
                    "function": {
                        "name": block.get("name", ""),
                        "arguments": json.dumps(block.get("input", {}), ensure_ascii=False),
                    },
                })

        message: dict[str, Any] = {
            "role": "assistant",
            "content": "\n".join(text_parts),
        }
        if tool_calls:
            message["tool_calls"] = tool_calls

        # Normalize usage fields
        raw_usage = data.get("usage") or {}
        usage = {
            "prompt_tokens": raw_usage.get("input_tokens", 0),
            "completion_tokens": raw_usage.get("output_tokens", 0),
            "total_tokens": raw_usage.get("input_tokens", 0) + raw_usage.get("output_tokens", 0),
        }

        return {"message": message, "usage": usage}

    # ── Main API call ──

    async def create_chat_completion(
        self,
        *,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[LLMTool] | None = None,
        temperature: float = 0.1,
        max_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS,
    ) -> dict[str, Any]:
        anthropic_messages = self._openai_messages_to_anthropic(
            _normalize_messages_for_api(messages)
        )

        payload: dict[str, Any] = {
            "model": self.model,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "messages": anthropic_messages,
        }
        if system_prompt.strip():
            payload["system"] = [
                {
                    "type": "text",
                    "text": system_prompt,
                    "cache_control": {"type": "ephemeral"},
                }
            ]
        if tools:
            anthropic_tools = [tool.as_anthropic_tool() for tool in tools]
            if anthropic_tools:
                anthropic_tools[-1]["cache_control"] = {"type": "ephemeral"}
            payload["tools"] = anthropic_tools

        async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT) as client:
            attempt = 0
            while True:
                attempt += 1
                try:
                    endpoint = (
                        f"{self.base_url}/messages"
                        if self.base_url.endswith("/v1")
                        else f"{self.base_url}/v1/messages"
                    )
                    response = await client.post(
                        endpoint,
                        headers={
                            "x-api-key": self.api_key,
                            "anthropic-version": self.ANTHROPIC_VERSION,
                            "anthropic-beta": "prompt-caching-2024-07-31",
                            "content-type": "application/json",
                        },
                        json=payload,
                    )
                    if response.status_code >= 500 or response.status_code == 429:
                        raise _RetryableAPIError(f"HTTP {response.status_code}: {_truncate_text(response.text, limit=500)}")
                    if response.is_error:
                        body = _truncate_text(response.text, limit=4000)
                        raise RuntimeError(
                            f"Anthropic Messages API returned HTTP {response.status_code}: {body}"
                        )
                    data = response.json()
                    return self._anthropic_response_to_openai(data)
                except (httpx.ReadTimeout, httpx.ConnectTimeout, httpx.ConnectError, httpx.RemoteProtocolError, _RetryableAPIError, json.JSONDecodeError) as exc:
                    if self.max_attempts and attempt >= self.max_attempts:
                        raise RuntimeError(
                            f"Anthropic LLM request failed after {attempt} attempt(s): {type(exc).__name__}: {exc}"
                        ) from exc
                    wait = min(_RETRY_BACKOFF_BASE * (2 ** (attempt - 1)), _RETRY_BACKOFF_MAX)
                    logger.warning("LLM request attempt %d failed (%s: %s), retrying in %ds…", attempt, type(exc).__name__, str(exc)[:200], wait)
                    await asyncio.sleep(wait)


class FallbackLLMClient:
    """Try a primary LLM client, then permanently use a fallback for this request."""

    def __init__(
        self,
        *,
        primary: OpenAICompatibleLLM | AnthropicCompatibleLLM,
        fallback: OpenAICompatibleLLM | AnthropicCompatibleLLM,
        primary_label: str,
        fallback_label: str,
    ) -> None:
        self.primary = primary
        self.fallback = fallback
        self.primary_label = primary_label
        self.fallback_label = fallback_label
        self._fallback_only = False

    async def create_chat_completion(
        self,
        *,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[LLMTool] | None = None,
        temperature: float = 0.1,
        max_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS,
    ) -> dict[str, Any]:
        if self._fallback_only:
            return await self.fallback.create_chat_completion(
                system_prompt=system_prompt,
                messages=messages,
                tools=tools,
                temperature=temperature,
                max_tokens=max_tokens,
            )
        try:
            return await self.primary.create_chat_completion(
                system_prompt=system_prompt,
                messages=messages,
                tools=tools,
                temperature=temperature,
                max_tokens=max_tokens,
            )
        except Exception as exc:
            logger.warning(
                "primary LLM %s failed; falling back to %s: %s",
                self.primary_label,
                self.fallback_label,
                str(exc)[:300],
                exc_info=True,
            )
            self._fallback_only = True
            return await self.fallback.create_chat_completion(
                system_prompt=system_prompt,
                messages=messages,
                tools=tools,
                temperature=temperature,
                max_tokens=max_tokens,
            )


def create_llm_client(
    *,
    model: str = WORKER_MODEL,
    api_key: str = WORKER_API_KEY,
    base_url: str = WORKER_BASE_URL,
    api_format: str = WORKER_FORMAT,
    fallback_model: str = "",
    fallback_api_key: str = "",
    fallback_base_url: str = "",
    fallback_api_format: str = "",
    primary_max_attempts: int | None = None,
) -> OpenAICompatibleLLM | AnthropicCompatibleLLM | FallbackLLMClient:
    """Factory: create the right LLM client based on api_format."""
    cls = AnthropicCompatibleLLM if api_format == "anthropic" else OpenAICompatibleLLM
    primary = cls(
        model=model,
        api_key=api_key,
        base_url=base_url,
        max_attempts=primary_max_attempts,
    )

    fallback_enabled = bool(fallback_model and fallback_base_url and fallback_api_key)
    same_backend = (
        fallback_model == model
        and fallback_base_url.rstrip("/") == base_url.rstrip("/")
        and (fallback_api_format or WORKER_FORMAT) == api_format
    )
    if not fallback_enabled or same_backend:
        return primary

    fallback_cls = AnthropicCompatibleLLM if fallback_api_format == "anthropic" else OpenAICompatibleLLM
    fallback = fallback_cls(
        model=fallback_model,
        api_key=fallback_api_key,
        base_url=fallback_base_url,
        max_attempts=None,
    )
    return FallbackLLMClient(
        primary=primary,
        fallback=fallback,
        primary_label=f"{api_format}:{model}",
        fallback_label=f"{fallback_api_format or WORKER_FORMAT}:{fallback_model}",
    )


def _build_request_payload(
    *,
    model: str,
    system_prompt: str,
    messages: list[dict[str, Any]],
    tools: list[LLMTool] | None = None,
    temperature: float = 0.1,
    max_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "model": model,
        "system_prompt": system_prompt,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    if tools:
        payload["tools"] = [tool.as_openai_tool() for tool in tools]
    return payload


def _build_repetition_guard(run_id: str) -> RepetitionGuard | None:
    workspace_dir = str(RUN_RESULTS.get(run_id, {}).get("workspace_dir", "")).strip()
    if not workspace_dir:
        return None
    return RepetitionGuard(Path(workspace_dir) / "state")


class ReadOnlyLLMAgent:
    """Plain prompt-response agent with no tool access."""

    def __init__(
        self,
        *,
        agent_name: str,
        system_prompt: str,
        model: str = WORKER_MODEL,
        base_url: str = "",
        api_key: str = "",
        api_format: str = "",
        fallback_model: str = "",
        fallback_base_url: str = "",
        fallback_api_key: str = "",
        fallback_api_format: str = "",
        primary_max_attempts: int | None = None,
    ) -> None:
        self.agent_name = agent_name
        self.system_prompt = system_prompt
        self.model = model
        kwargs: dict[str, Any] = {"model": model}
        if base_url:
            kwargs["base_url"] = base_url
        if api_key:
            kwargs["api_key"] = api_key
        if api_format:
            kwargs["api_format"] = api_format
        if fallback_model:
            kwargs["fallback_model"] = fallback_model
        if fallback_base_url:
            kwargs["fallback_base_url"] = fallback_base_url
        if fallback_api_key:
            kwargs["fallback_api_key"] = fallback_api_key
        if fallback_api_format:
            kwargs["fallback_api_format"] = fallback_api_format
        if primary_max_attempts is not None:
            kwargs["primary_max_attempts"] = primary_max_attempts
        self.client = create_llm_client(**kwargs)

    async def run(self, prompt: str) -> str:
        request_messages = [{"role": "user", "content": prompt}]
        request_payload = _build_request_payload(
            model=self.model,
            system_prompt=self.system_prompt,
            messages=request_messages,
        )
        log_agent_event(
            self.agent_name,
            "llm_request",
            summary="普通 LLM 请求",
            payload=request_payload,
        )
        response = await self.client.create_chat_completion(
            system_prompt=self.system_prompt,
            messages=request_messages,
        )
        text = _extract_text_content(response["message"].get("content"))
        log_agent_event(
            self.agent_name,
            "llm_response",
            summary="普通 LLM 响应",
            payload={
                "message": response["message"],
                "usage": response.get("usage") or {},
            },
        )
        if not text.strip():
            raise RuntimeError(f"Agent {self.agent_name} returned no assistant text")
        return text


class MCPOnlyWorkerLLMAgent:
    """Worker agent that can only call explicitly provided MCP-style tools."""

    def __init__(
        self,
        *,
        agent_name: str,
        system_prompt: str,
        tools: list[LLMTool],
        model: str = WORKER_MODEL,
        max_turns: int | None = DEFAULT_MAX_TURNS,
        task_reminder: str = "",
        execution_scope: str = "",
        base_url: str = "",
        api_key: str = "",
        api_format: str = "",
        fallback_model: str = "",
        fallback_base_url: str = "",
        fallback_api_key: str = "",
        fallback_api_format: str = "",
        primary_max_attempts: int | None = None,
    ) -> None:
        self.agent_name = agent_name
        self.system_prompt = system_prompt
        self.tools = tools
        self.model = model
        self.max_turns = max_turns
        self.task_reminder = str(task_reminder or "").strip()
        self.execution_scope = str(execution_scope or "").strip()
        kwargs: dict[str, Any] = {"model": model}
        if base_url:
            kwargs["base_url"] = base_url
        if api_key:
            kwargs["api_key"] = api_key
        if api_format:
            kwargs["api_format"] = api_format
        if fallback_model:
            kwargs["fallback_model"] = fallback_model
        if fallback_base_url:
            kwargs["fallback_base_url"] = fallback_base_url
        if fallback_api_key:
            kwargs["fallback_api_key"] = fallback_api_key
        if fallback_api_format:
            kwargs["fallback_api_format"] = fallback_api_format
        if primary_max_attempts is not None:
            kwargs["primary_max_attempts"] = primary_max_attempts
        self.client = create_llm_client(**kwargs)
        self.tool_by_name = {tool.name: tool for tool in tools}

    async def run(self, prompt: str) -> str:
        messages: list[dict[str, Any]] = [{"role": "user", "content": prompt}]
        turn = 0

        while True:
            turn += 1

            # ── Sliding window: compact old messages if needed ──
            messages = await _compact_messages(
                messages, self.client, self.model, self.agent_name,
            )

            effective_system_prompt = self.system_prompt

            request_payload = _build_request_payload(
                model=self.model,
                system_prompt=effective_system_prompt,
                messages=messages,
                tools=self.tools,
            )
            log_agent_event(
                self.agent_name,
                "llm_request",
                summary=f"第 {turn} 轮 LLM 请求",
                payload=request_payload,
                meta={
                    "model": self.model,
                    "turn": turn,
                    "max_turns": self.max_turns,
                    "tools": [tool.name for tool in self.tools],
                },
            )
            response = await self.client.create_chat_completion(
                system_prompt=effective_system_prompt,
                messages=messages,
                tools=self.tools,
            )
            message = response["message"]
            assistant_text = _extract_text_content(message.get("content"))
            tool_calls = message.get("tool_calls") or []
            if not tool_calls and assistant_text.strip():
                repaired_text, recovered_tool_calls = _extract_textual_tool_calls(assistant_text)
                if recovered_tool_calls:
                    log_agent_event(
                        self.agent_name,
                        "text_tool_call_recovered",
                        summary=f"Recovered {len(recovered_tool_calls)} textual tool call(s)",
                        payload={
                            "raw_content": _truncate_text(assistant_text),
                            "recovered_tool_calls": recovered_tool_calls,
                            "turn": turn,
                        },
                    )
                    assistant_text = repaired_text
                    tool_calls = recovered_tool_calls
            log_agent_event(
                self.agent_name,
                "llm_response",
                summary=f"第 {turn} 轮 LLM 响应",
                payload={
                    "message": message,
                    "usage": response.get("usage") or {},
                },
                meta={
                    "turn": turn,
                    "max_turns": self.max_turns,
                    "has_tool_calls": len(tool_calls),
                    "usage": response.get("usage") or {},
                },
            )

            if not tool_calls:
                if assistant_text.strip():
                    return assistant_text
                raise RuntimeError(f"Agent {self.agent_name} returned no assistant text")

            if self.max_turns is not None and turn >= self.max_turns:
                final_messages = list(messages)
                if assistant_text.strip():
                    final_messages.append(
                        {
                            "role": "assistant",
                            "content": assistant_text,
                        }
                    )
                final_messages.append(
                    {
                        "role": "user",
                        "content": (
                            "不要再调用任何工具。"
                            "基于当前已经获得的全部信息，立即给出最终结果。"
                            "如果证据不足，就明确保留已验证事实、关键证据和缺口。"
                            "严格按当前任务要求的输出格式返回。"
                        ),
                    }
                )
                final_request_payload = _build_request_payload(
                    model=self.model,
                    system_prompt=self.system_prompt,
                    messages=final_messages,
                )
                log_agent_event(
                    self.agent_name,
                    "llm_request",
                    summary=f"第 {turn} 轮达到上限，强制最终收口",
                    payload=final_request_payload,
                    meta={
                        "model": self.model,
                        "turn": turn,
                        "max_turns": self.max_turns,
                        "tools": [tool.name for tool in self.tools],
                    },
                )
                final_response = await self.client.create_chat_completion(
                    system_prompt=self.system_prompt,
                    messages=final_messages,
                )
                final_text = _extract_text_content(final_response["message"].get("content"))
                log_agent_event(
                    self.agent_name,
                    "llm_response",
                    summary=f"第 {turn} 轮强制最终收口响应",
                    payload={
                        "message": final_response["message"],
                        "usage": final_response.get("usage") or {},
                    },
                    meta={
                        "turn": turn,
                        "max_turns": self.max_turns,
                        "has_tool_calls": len(final_response["message"].get("tool_calls") or []),
                        "usage": final_response.get("usage") or {},
                    },
                )
                if final_text.strip():
                    return final_text
                raise RuntimeError(
                    f"Agent {self.agent_name} reached max_turns={self.max_turns} but returned no final assistant text"
                )

            messages.append(
                {
                    "role": "assistant",
                    "content": assistant_text or "",
                    "tool_calls": tool_calls,
                }
            )

            for raw_tool_call in tool_calls:
                tool_call_id = str(raw_tool_call.get("id") or f"tool_call_{turn}")
                function_payload = raw_tool_call.get("function") or {}
                requested_tool_name = str(function_payload.get("name") or "").strip()
                raw_arguments = _parse_tool_arguments(function_payload.get("arguments"))
                tool_name, arguments, resolution_meta = _resolve_tool_request(
                    requested_tool_name,
                    raw_arguments,
                    available_tools=set(self.tool_by_name),
                )
                tool_started_at = time.perf_counter()
                run_id = CURRENT_RUN_ID.get().strip()
                guard = _build_repetition_guard(run_id) if run_id else None
                guard_scope = "::".join(
                    part
                    for part in (
                        self.agent_name,
                        self.execution_scope or self.task_reminder[:80],
                    )
                    if part
                )

                log_agent_event(
                    self.agent_name,
                    "tool_call",
                    summary=tool_name or MCP_EXECUTE_CODE_TOOL_NAME,
                    payload={
                        "tool_call_id": tool_call_id,
                        "tool_name": tool_name,
                        "requested_tool_name": requested_tool_name,
                        "arguments": arguments,
                        "turn": turn,
                    },
                    meta={
                        "tool_name": tool_name,
                        "requested_tool_name": requested_tool_name,
                        "tool_call_id": tool_call_id,
                        "turn": turn,
                        **resolution_meta,
                    },
                )

                tool = self.tool_by_name.get(tool_name)
                if tool is None:
                    available_tools = sorted(self.tool_by_name)
                    tool_result: Any = {
                        "error": f"unknown tool: {requested_tool_name or tool_name}",
                        "available_tools": available_tools,
                    }
                    normalized_tool_name = str(resolution_meta.get("normalized_tool_name") or "").strip()
                    if normalized_tool_name and normalized_tool_name in available_tools:
                        tool_result["hint"] = f"use exact tool name: {normalized_tool_name}"
                    elif available_tools:
                        tool_result["hint"] = f"available tools: {', '.join(available_tools)}"
                elif guard is not None and guard.should_block(
                    scope=guard_scope or self.agent_name,
                    kind="tool",
                    name=tool_name,
                    arguments=arguments,
                ):
                    tool_result = {
                        "error": (
                            f"repetition_guard blocked repeated tool call: {tool_name}. "
                            "Same arguments and same output were observed in the same execution scope."
                        ),
                    }
                else:
                    try:
                        tool_result = await tool.handler(arguments)
                    except Exception as exc:  # pragma: no cover - defensive logging path
                        logger.exception("worker tool failed: agent=%s tool=%s", self.agent_name, tool_name)
                        tool_result = {
                            "error": f"{type(exc).__name__}: {exc}",
                        }
                if guard is not None:
                    guard.register(
                        scope=guard_scope or self.agent_name,
                        kind="tool",
                        name=tool_name,
                        arguments=arguments,
                        result=tool_result,
                    )

                duration_ms = round((time.perf_counter() - tool_started_at) * 1000, 1)
                log_agent_event(
                    self.agent_name,
                    "tool_result",
                    summary=tool_name or MCP_EXECUTE_CODE_TOOL_NAME,
                    payload={
                        "tool_call_id": tool_call_id,
                        "tool_name": tool_name,
                        "requested_tool_name": requested_tool_name,
                        "result": tool_result,
                        "turn": turn,
                        "duration_ms": duration_ms,
                    },
                    meta={
                        "tool_name": tool_name,
                        "requested_tool_name": requested_tool_name,
                        "tool_call_id": tool_call_id,
                        "turn": turn,
                        "duration_ms": duration_ms,
                        **resolution_meta,
                    },
                )

                # Smart compression + memory extraction
                raw_result_text = _stringify_json(tool_result)
                tool_result_text = _compress_tool_output(tool_name, raw_result_text)

                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tool_call_id,
                        "content": tool_result_text,
                    }
                )

            if self.task_reminder:
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            "当前任务提醒：\n"
                            f"{self.task_reminder}\n\n"
                            "如果还需要继续调用工具，必须严格围绕这条任务推进；"
                            "如果证据已经足够，就直接按要求输出最终结果。"
                        ),
                    }
                )


async def run_sync_in_thread(function: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Any:
    return await asyncio.to_thread(function, *args, **kwargs)

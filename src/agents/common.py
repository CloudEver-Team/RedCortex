"""Shared Claude agent helpers."""

from __future__ import annotations

import dataclasses
import json
import logging
import os
import re
from pathlib import Path
from typing import Any, Dict, Optional

from dotenv import load_dotenv

from src.core.query_runner import DEFAULT_QUERY_TOOLS, extract_text_blocks, log_agent_message, log_agent_output

try:
    from claude_agent_sdk import AssistantMessage, ClaudeAgentOptions, ResultMessage, query
except ImportError:  # pragma: no cover - optional runtime dependency
    AssistantMessage = ResultMessage = query = ClaudeAgentOptions = None


logger = logging.getLogger(__name__)

PROJECT_ROOT = Path("/opt/tecent_penetration_simple")
LEGACY_PROJECT_ROOT = Path("/opt/tecent_penetration")

for env_file in (PROJECT_ROOT / ".env", LEGACY_PROJECT_ROOT / ".env"):
    if env_file.exists():
        load_dotenv(env_file)

if os.getenv("DEEPSEEK_API_KEY"):
    os.environ.setdefault("ANTHROPIC_BASE_URL", "https://api.deepseek.com/anthropic")
    os.environ.setdefault("ANTHROPIC_AUTH_TOKEN", os.environ["DEEPSEEK_API_KEY"])
    os.environ.setdefault("ANTHROPIC_MODEL", "deepseek-chat")


def default_workdir(dirname: str) -> Path:
    return PROJECT_ROOT / "runtime" / dirname


def extract_node_ids(text: str) -> list[str]:
    candidates = re.findall(r"\b[a-zA-Z][a-zA-Z0-9_.-]*-\d+\b", text)
    deduped: list[str] = []
    seen = set()
    for candidate in candidates:
        if candidate not in seen:
            seen.add(candidate)
            deduped.append(candidate)
    return deduped


def has_worker_results(prompt: str) -> bool:
    markers = (
        '"task_status"',
        '"raw_result"',
        "Mock information gathering completed.",
        "Mock exploitation completed.",
    )
    return any(marker in prompt for marker in markers)


class BaseClaudeAgent:
    """Base runner with streaming logging and mock fallback."""

    def __init__(self, *, agent_id: str, system_prompt: str) -> None:
        self.agent_id = agent_id
        self.system_prompt = system_prompt.strip()
        self.options = self._build_options()

    def _build_options(self) -> Any:
        return None

    async def run(self, prompt: str) -> str:
        force_mock = os.getenv("SIMPLE_AGENT_MODE", "").lower() == "mock"
        if self.options is None or query is None or force_mock:
            final_text = self.mock_response(prompt)
            log_agent_output(self.agent_id, final_text)
            return final_text

        response_text = ""
        try:
            async for message in query(prompt=prompt, options=self.options):
                log_agent_message(self.agent_id, message)
                if AssistantMessage is not None and isinstance(message, AssistantMessage):
                    text = extract_text_blocks(message)
                    if text:
                        response_text = text
                elif ResultMessage is not None and isinstance(message, ResultMessage):
                    break
        except Exception as exc:  # pragma: no cover - depends on external runtime
            logger.warning("Agent %s falling back to mock response: %s", self.agent_id, exc)
            response_text = ""

        final_text = response_text or self.mock_response(prompt)
        log_agent_output(self.agent_id, final_text)
        return final_text

    def mock_response(self, prompt: str) -> str:
        return json.dumps(
            {
                "agent_id": self.agent_id,
                "status": "mock",
                "message": "Claude agent SDK unavailable or mock mode enabled.",
            },
            ensure_ascii=False,
        )


class BaseChatAgent(BaseClaudeAgent):
    """Main agent: simple text conversation, no special Claude workspace config."""

    def _build_options(self) -> Any:
        if ClaudeAgentOptions is None:
            return None
        return ClaudeAgentOptions(system_prompt=self.system_prompt)


class BaseSkillAgent(BaseClaudeAgent):
    """Worker/summarizer agent: Claude workspace config comes from cwd."""

    def __init__(self, *, agent_id: str, system_prompt: str, cwd: Path) -> None:
        self.cwd = cwd
        super().__init__(agent_id=agent_id, system_prompt=system_prompt)

    def _build_options(self) -> Any:
        if ClaudeAgentOptions is None:
            return None

        options = ClaudeAgentOptions(
            cwd=self.cwd,
            system_prompt=self.system_prompt,
            permission_mode="bypassPermissions",
            setting_sources=["project", "local"],
            tools=DEFAULT_QUERY_TOOLS,
        )
        if (self.cwd / ".mcp.json").exists():
            options = dataclasses.replace(
                options,
                mcp_servers=self.cwd / ".mcp.json",
                extra_args={"strict-mcp-config": None},
            )
        return options


class NamedTaskWorkerMixin:
    async def run_named_task(
        self,
        task_description: str,
        *,
        agent_name: str = "",
    ) -> str:
        pieces = []
        if agent_name:
            pieces.append(f"Use the {agent_name}:")
        pieces.append(task_description.strip())
        return await self.run("\n".join(piece for piece in pieces if piece))

"""Authorized verification agents."""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any, Dict, Optional

from dotenv import load_dotenv

from src.core.query_runner import log_agent_message, log_agent_output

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

DEFAULT_MODEL = os.getenv("ANTHROPIC_MODEL") or "deepseek-chat"
DEFAULT_MAX_TURNS = 50

VERIFICATION_MAIN_PROMPT = """
你是【验证主agent】。
输入是单节点路径图、节点信息文件、精简上下文，以及历史验证反馈。
你需要决定下一轮是否继续派发只读验证子任务，或者直接给出本轮结论。
结论格式包括：是否完成本轮目标、关键发现、建议、以及下一步路由。
只返回 JSON。
""".strip()

VERIFICATION_WORKER_PROMPT = """
你是【验证子agent】。
你的任务是基于给定描述执行授权的安全验证、配置核查、证据确认或风险复核，并返回结构化结果。
不要执行破坏性动作，不要做未授权利用。
""".strip()


class VerifierAgent:
    agent_id = "verification-main"

    def __init__(self, cwd: str | Path) -> None:
        if ClaudeAgentOptions is None or query is None:
            raise RuntimeError("claude_agent_sdk is required for VerifierAgent")
        self.cwd = Path(cwd)
        self.options = ClaudeAgentOptions(
            cwd=self.cwd,
            system_prompt=VERIFICATION_MAIN_PROMPT,
            model=DEFAULT_MODEL,
            max_turns=DEFAULT_MAX_TURNS,
            tools=[],
        )

    async def run(self, prompt: str) -> str:
        response_text = ""
        try:
            async for message in query(prompt=prompt, options=self.options):
                log_agent_message(self.agent_id, message)
                if isinstance(message, AssistantMessage):
                    text = "".join(
                        block.text
                        for block in getattr(message, "content", [])
                        if isinstance(getattr(block, "text", None), str)
                    )
                    if text:
                        response_text = text
                elif isinstance(message, ResultMessage):
                    break
        except Exception:
            logger.exception("Agent %s failed while processing prompt", self.agent_id)
            raise

        if not response_text.strip():
            raise RuntimeError(f"Agent {self.agent_id} returned no assistant text")

        log_agent_output(self.agent_id, response_text)
        return response_text


class VerifierWorkerAgent:
    agent_id = "verification-worker"

    def __init__(self, cwd: str | Path) -> None:
        if ClaudeAgentOptions is None or query is None:
            raise RuntimeError("claude_agent_sdk is required for VerifierWorkerAgent")
        self.cwd = Path(cwd)
        self.options = ClaudeAgentOptions(
            cwd=self.cwd,
            model=DEFAULT_MODEL,
            max_turns=DEFAULT_MAX_TURNS,
            permission_mode="bypassPermissions",
            setting_sources=["project", "local"],
            system_prompt=VERIFICATION_WORKER_PROMPT,
            tools={"type": "preset", "preset": "claude_code"},
        )

    async def run(self, prompt: str) -> str:
        response_text = ""
        try:
            async for message in query(prompt=prompt, options=self.options):
                log_agent_message(self.agent_id, message)
                if isinstance(message, AssistantMessage):
                    text = "".join(
                        block.text
                        for block in getattr(message, "content", [])
                        if isinstance(getattr(block, "text", None), str)
                    )
                    if text:
                        response_text = text
                elif isinstance(message, ResultMessage):
                    break
        except Exception:
            logger.exception("Agent %s failed while processing prompt", self.agent_id)
            raise

        if not response_text.strip():
            raise RuntimeError(f"Agent {self.agent_id} returned no assistant text")

        log_agent_output(self.agent_id, response_text)
        return response_text

    async def run_named_task(
        self,
        task_description: str,
        *,
        agent_name: str = "",
        context: Optional[Dict[str, Any]] = None,
    ) -> str:
        pieces = []
        if agent_name:
            pieces.append(f"Use the {agent_name}:")
        pieces.append(task_description.strip())
        if context:
            pieces.append(f"\nContext:\n{context}")
        return await self.run("\n".join(piece for piece in pieces if piece))

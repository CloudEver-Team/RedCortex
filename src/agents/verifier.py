"""验证阶段 agent 封装：当前主链未接入，但保留为后续只读复核阶段扩展点。"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict, Optional

from src.core.config import DEFAULT_MAX_TURNS, DEFAULT_MODEL
from src.core.project_paths import DEFAULT_RUNTIME_DIR
from src.core.query_runner import log_agent_message

try:
    from claude_agent_sdk import AssistantMessage, ClaudeAgentOptions, ResultMessage, query
except ImportError:  # pragma: no cover - optional runtime dependency
    AssistantMessage = ResultMessage = query = ClaudeAgentOptions = None


logger = logging.getLogger(__name__)

DEFAULT_PROMPT_DIR = DEFAULT_RUNTIME_DIR / "claude_code_verify"
DEFAULT_MAIN_PROMPT_FILE = DEFAULT_PROMPT_DIR / "main_system_prompt.md"
DEFAULT_WORKER_PROMPT_FILE = DEFAULT_PROMPT_DIR / "worker_system_prompt.md"


class VerifierAgent:
    """验证主 agent：当前未挂到 SystemOrchestrator 主链，作为预留模块保留。"""

    agent_name = "verification-main"

    def __init__(self, cwd: str | Path) -> None:
        """构造只读验证主 agent 的 SDK 配置；主 agent 这里不启用工具。"""
        if ClaudeAgentOptions is None or query is None:
            raise RuntimeError("claude_agent_sdk is required for VerifierAgent")
        self.cwd = Path(cwd)
        prompt_file = self.cwd / "main_system_prompt.md"
        if not prompt_file.is_file():
            prompt_file = DEFAULT_MAIN_PROMPT_FILE
        self.options = ClaudeAgentOptions(
            cwd=self.cwd,
            system_prompt=prompt_file.read_text(encoding="utf-8").strip(),
            model=DEFAULT_MODEL,
            max_turns=DEFAULT_MAX_TURNS,
            tools=[],
            thinking={"type": "disabled"},
        )

    async def run(self, prompt: str) -> str:
        """执行一次验证主 agent 推理，并返回最终助手文本。"""
        response_text = ""
        try:
            async for message in query(prompt=prompt, options=self.options):
                log_agent_message(self.agent_name, message)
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
            logger.exception("Agent %s failed while processing prompt", self.agent_name)
            raise

        if not response_text.strip():
            raise RuntimeError(f"Agent {self.agent_name} returned no assistant text")

        return response_text


class VerifierWorkerAgent:
    """验证子 agent：执行授权范围内的只读核查和证据复核任务。"""

    agent_name = "verification-worker"

    def __init__(self, cwd: str | Path) -> None:
        """初始化验证 worker 的运行目录、系统提示词和 claude_code 工具预设。"""
        if ClaudeAgentOptions is None or query is None:
            raise RuntimeError("claude_agent_sdk is required for VerifierWorkerAgent")
        self.cwd = Path(cwd)
        prompt_file = self.cwd / "worker_system_prompt.md"
        if not prompt_file.is_file():
            prompt_file = DEFAULT_WORKER_PROMPT_FILE
        self.options = ClaudeAgentOptions(
            cwd=self.cwd,
            model=DEFAULT_MODEL,
            max_turns=DEFAULT_MAX_TURNS,
            permission_mode="bypassPermissions",
            setting_sources=["project", "local"],
            system_prompt=prompt_file.read_text(encoding="utf-8").strip(),
            tools={"type": "preset", "preset": "claude_code"},
            thinking={"type": "disabled"},
        )

    async def run(self, prompt: str) -> str:
        """执行一次验证 worker 推理，并提取最终文本输出。"""
        response_text = ""
        try:
            async for message in query(prompt=prompt, options=self.options):
                log_agent_message(self.agent_name, message)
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
            logger.exception("Agent %s failed while processing prompt", self.agent_name)
            raise

        if not response_text.strip():
            raise RuntimeError(f"Agent {self.agent_name} returned no assistant text")

        return response_text

    async def run_named_task(
        self,
        task_description: str,
        *,
        agent_name: str = "",
        context: Optional[Dict[str, Any]] = None,
    ) -> str:
        """按可选 agent_name/context 组装任务 prompt，然后复用 run() 执行。"""
        pieces = []
        if agent_name:
            pieces.append(f"Use the {agent_name}:")
        pieces.append(task_description.strip())
        if context:
            pieces.append(f"\nContext:\n{context}")
        return await self.run("\n".join(piece for piece in pieces if piece))

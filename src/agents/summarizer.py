"""上下文精简 agent 封装：压缩 topology/node 文件，只保留下一轮有用且可复核的信息。"""

from __future__ import annotations

import logging
import traceback
from pathlib import Path

from src.core.config import DEFAULT_MAX_TURNS, DEFAULT_MODEL
from src.agents.prompt_loader import render_runtime_prompt
from src.core.project_paths import DEFAULT_RUNTIME_DIR, PROJECT_ROOT
from src.core.query_runner import log_agent_message
from src.core.run_events import emit_agent_output

try:
    from claude_agent_sdk import AssistantMessage, ClaudeAgentOptions, ResultMessage, query
except ImportError:  # pragma: no cover - optional runtime dependency
    AssistantMessage = ResultMessage = query = ClaudeAgentOptions = None


logger = logging.getLogger(__name__)

DEFAULT_PROMPT_FILE = DEFAULT_RUNTIME_DIR / "claude_code_summarize" / "system_prompt.md"
DEFAULT_TOPOLOGY_FILE = PROJECT_ROOT / "src" / "file" / "topology.md"


class SummarizerAgent:
    """上下文精简 agent：整理并压缩主拓扑和节点文件，减少下一轮 prompt 噪音。"""

    agent_name = "context-summarizer"

    def __init__(
        self,
        cwd: str | Path,
        topology_file: str | Path = DEFAULT_TOPOLOGY_FILE,
    ) -> None:
        """构造 SDK 调用参数；精简阶段需要读写文件，因此启用 claude_code 预设工具。"""
        if ClaudeAgentOptions is None or query is None:
            raise RuntimeError("claude_agent_sdk is required for SummarizerAgent")
        self.cwd = Path(cwd)
        self.topology_file = Path(topology_file).resolve()
        prompt_file = self.cwd / "system_prompt.md"
        if not prompt_file.is_file():
            prompt_file = DEFAULT_PROMPT_FILE
        self.options = ClaudeAgentOptions(
            cwd=self.cwd,
            model=DEFAULT_MODEL,
            max_turns=DEFAULT_MAX_TURNS,
            permission_mode="bypassPermissions",
            setting_sources=["project"],
            system_prompt=render_runtime_prompt(
                prompt_file,
                {"topology_file": str(self.topology_file)},
            ),
            tools={"type": "preset", "preset": "claude_code"},
           # thinking={"type": "disabled"},
        )

    async def run(self, prompt: str) -> str:
        """执行精简 agent 推理，并返回最后一条非空 Assistant 文本。"""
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
            emit_agent_output(self.agent_name, traceback.format_exc().rstrip())
            logger.exception("Agent %s failed while processing prompt", self.agent_name)
            raise

        if not response_text.strip():
            emit_agent_output(
                self.agent_name,
                f"RuntimeError: Agent {self.agent_name} returned no assistant text",
            )
            raise RuntimeError(f"Agent {self.agent_name} returned no assistant text")

        return response_text

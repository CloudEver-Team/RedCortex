"""路径规划 agent 封装：基于最新 topology 输出下一步攻击路径和节点级验证建议。"""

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

DEFAULT_PROMPT_FILE = DEFAULT_RUNTIME_DIR / "claude_code_path_plan" / "system_prompt.md"
DEFAULT_TOPOLOGY_FILE = PROJECT_ROOT / "src" / "file" / "topology.md"


class PathPlannerAgent:
    """单节点 agent：读取拓扑文本后输出全局路径规划和节点级优先级建议。"""

    agent_name = "path-planner"

    def __init__(
        self,
        cwd: str | Path,
        topology_file: str | Path = DEFAULT_TOPOLOGY_FILE,
    ) -> None:
        """绑定运行目录、拓扑路径和模型参数。"""
        if ClaudeAgentOptions is None or query is None:
            raise RuntimeError("claude_agent_sdk is required for PathPlannerAgent")
        self.cwd = Path(cwd)
        self.topology_file = Path(topology_file).resolve()
        prompt_file = self.cwd / "system_prompt.md"
        if not prompt_file.is_file():
            prompt_file = DEFAULT_PROMPT_FILE
        self.options = ClaudeAgentOptions(
            cwd=self.cwd,
            system_prompt=render_runtime_prompt(
                prompt_file,
                {"topology_file": str(self.topology_file)},
            ),
            model=DEFAULT_MODEL,
            max_turns=DEFAULT_MAX_TURNS,
            setting_sources=["project"],
            #thinking={"type": "disabled"},
        )

    async def run(self, prompt: str) -> str:
        """调用路径规划 agent，并提取最后一条非空 Assistant 文本作为阶段输出。"""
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

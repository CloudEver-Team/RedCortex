"""路径规划 agent 封装：基于最新 topology 输出下一步攻击路径和节点级验证建议。"""

from __future__ import annotations

import logging
import os
from pathlib import Path

from dotenv import load_dotenv

from src.agents.prompt_loader import render_runtime_prompt
from src.core.project_paths import DEFAULT_RUNTIME_DIR, LEGACY_PROJECT_ROOT, PROJECT_ROOT
from src.core.query_runner import log_agent_message

try:
    from claude_agent_sdk import AssistantMessage, ClaudeAgentOptions, ResultMessage, query
except ImportError:  # pragma: no cover - optional runtime dependency
    AssistantMessage = ResultMessage = query = ClaudeAgentOptions = None


logger = logging.getLogger(__name__)

# 运行前先加载 .env，优先当前仓库，兼容旧仓库目录。
for env_file in (PROJECT_ROOT / ".env", LEGACY_PROJECT_ROOT / ".env"):
    if env_file.exists():
        load_dotenv(env_file)

# 自动把 DeepSeek Key 映射成 Anthropic 兼容变量，减少部署侧配置项。
if os.getenv("DEEPSEEK_API_KEY"):
    os.environ.setdefault("ANTHROPIC_BASE_URL", "https://api.deepseek.com/anthropic")
    os.environ.setdefault("ANTHROPIC_AUTH_TOKEN", os.environ["DEEPSEEK_API_KEY"])
    os.environ.setdefault("ANTHROPIC_MODEL", "deepseek-chat")

DEFAULT_MODEL = os.getenv("ANTHROPIC_MODEL") or "deepseek-chat"
DEFAULT_MAX_TURNS = 50
DEFAULT_PROMPT_DIR = DEFAULT_RUNTIME_DIR / "claude_code_path_plan"
DEFAULT_PROMPT_FILE = DEFAULT_PROMPT_DIR / "system_prompt.md"
DEFAULT_TOPOLOGY_FILE = PROJECT_ROOT / "src" / "file" / "topology.md"

PATH_PLANNER_SYSTEM_PROMPT_TEMPLATE = DEFAULT_PROMPT_FILE.read_text(
    encoding="utf-8"
).strip()


def build_path_planner_system_prompt(
    topology_file: str | Path,
    prompt_dir: str | Path = DEFAULT_PROMPT_DIR,
) -> str:
    prompt_file = Path(prompt_dir) / "system_prompt.md"
    if not prompt_file.is_file():
        prompt_file = DEFAULT_PROMPT_FILE
    return render_runtime_prompt(
        prompt_file,
        topology_file=Path(topology_file).resolve(),
    )


PATH_PLANNER_SYSTEM_PROMPT = build_path_planner_system_prompt(DEFAULT_TOPOLOGY_FILE)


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
        self.options = ClaudeAgentOptions(
            cwd=self.cwd,
            system_prompt=build_path_planner_system_prompt(
                self.topology_file,
                self.cwd,
            ),
            model=DEFAULT_MODEL,
            max_turns=DEFAULT_MAX_TURNS,
            setting_sources=["project"],
            thinking={"type": "disabled"},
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
            logger.exception("Agent %s failed while processing prompt", self.agent_name)
            raise

        if not response_text.strip():
            raise RuntimeError(f"Agent {self.agent_name} returned no assistant text")

        return response_text

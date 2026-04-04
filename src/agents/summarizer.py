"""上下文精简 agent 封装：压缩 topology/node 文件，只保留下一轮有用且可复核的信息。"""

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

# 加载当前项目或旧项目目录下的 .env，保证模型网关变量在 SDK 初始化前就绪。
for env_file in (PROJECT_ROOT / ".env", LEGACY_PROJECT_ROOT / ".env"):
    if env_file.exists():
        load_dotenv(env_file)

# 只配置 DeepSeek Key 时，自动补齐 Anthropic 兼容接口地址、Token 和默认模型名。
if os.getenv("DEEPSEEK_API_KEY"):
    os.environ.setdefault("ANTHROPIC_BASE_URL", "https://api.deepseek.com/anthropic")
    os.environ.setdefault("ANTHROPIC_AUTH_TOKEN", os.environ["DEEPSEEK_API_KEY"])
    os.environ.setdefault("ANTHROPIC_MODEL", "deepseek-chat")

DEFAULT_MODEL = os.getenv("ANTHROPIC_MODEL") or "deepseek-chat"
DEFAULT_MAX_TURNS = 50
DEFAULT_PROMPT_DIR = DEFAULT_RUNTIME_DIR / "claude_code_summarize"
DEFAULT_PROMPT_FILE = DEFAULT_PROMPT_DIR / "system_prompt.md"
DEFAULT_TOPOLOGY_FILE = PROJECT_ROOT / "src" / "file" / "topology.md"

SUMMARIZER_SYSTEM_PROMPT_TEMPLATE = DEFAULT_PROMPT_FILE.read_text(
    encoding="utf-8"
).strip()


def build_summarizer_system_prompt(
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


SUMMARIZER_SYSTEM_PROMPT = build_summarizer_system_prompt(DEFAULT_TOPOLOGY_FILE)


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
        self.options = ClaudeAgentOptions(
            cwd=self.cwd,
            model=DEFAULT_MODEL,
            max_turns=DEFAULT_MAX_TURNS,
            permission_mode="bypassPermissions",
            setting_sources=["project"],
            system_prompt=build_summarizer_system_prompt(
                self.topology_file,
                self.cwd,
            ),
            tools={"type": "preset", "preset": "claude_code"},
            thinking={"type": "disabled"},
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
            logger.exception("Agent %s failed while processing prompt", self.agent_name)
            raise

        if not response_text.strip():
            raise RuntimeError(f"Agent {self.agent_name} returned no assistant text")

        return response_text

"""Context compaction agent."""

from __future__ import annotations

import logging
import os
from pathlib import Path

from dotenv import load_dotenv

from src.core.project_paths import LEGACY_PROJECT_ROOT, PROJECT_ROOT
from src.core.query_runner import log_agent_message

try:
    from claude_agent_sdk import AssistantMessage, ClaudeAgentOptions, ResultMessage, query
except ImportError:  # pragma: no cover - optional runtime dependency
    AssistantMessage = ResultMessage = query = ClaudeAgentOptions = None


logger = logging.getLogger(__name__)

for env_file in (PROJECT_ROOT / ".env", LEGACY_PROJECT_ROOT / ".env"):
    if env_file.exists():
        load_dotenv(env_file)

if os.getenv("DEEPSEEK_API_KEY"):
    os.environ.setdefault("ANTHROPIC_BASE_URL", "https://api.deepseek.com/anthropic")
    os.environ.setdefault("ANTHROPIC_AUTH_TOKEN", os.environ["DEEPSEEK_API_KEY"])
    os.environ.setdefault("ANTHROPIC_MODEL", "deepseek-chat")

DEFAULT_MODEL = os.getenv("ANTHROPIC_MODEL") or "deepseek-chat"
DEFAULT_MAX_TURNS = 50
DEFAULT_TOPOLOGY_FILE = PROJECT_ROOT / "src" / "file" / "topology.md"

SUMMARIZER_SYSTEM_PROMPT_TEMPLATE = """
你是【上下文精简agent】。
拓扑主文件路径：{topology_file}

你的任务：
- 读取当前 topology.md。
- 如需节点细节，只能从 topology.md 中提取节点文件路径后再读取对应节点文件。
- 如果 topology.md 里的节点文件路径是相对路径，必须按 topology.md 所在目录解析成真实文件路径。
- 精简 topology.md 和对应节点文件。
- 只保留以下信息：
  - 已验证事实
  - 对后续 agent 继续推进有价值的信息
  - 能避免后续重复犯错的失败结论、限制条件、无效路径
- 删除重复内容、空话、低价值过程描述、已经失效或未验证的猜测。
- 不要臆造新事实；只允许压缩、重写、保留现有已验证信息。

数据约束：
- topology.md 是全局事实主文件。
- 节点文件路径必须来自 topology.md，禁止臆造。
- 如果节点文件路径是相对路径，以 topology.md 所在目录为基准解析。

最后只返回 JSON，格式如下：
{
  "topology_content": "精简后的 topology.md",
  "node_contents": [
    {"node_id": "target-01", "content": "精简后的节点文件内容"}
  ]
}

要求：
- `topology_content` 必须是完整可直接覆盖写回的 Markdown。
- `node_contents` 中的每个 `content` 也必须是完整可直接覆盖写回的 Markdown。
- 只精简 topology.md 中明确引用到的节点文件。
	""".strip()


def build_summarizer_system_prompt(topology_file: str | Path) -> str:
    return SUMMARIZER_SYSTEM_PROMPT_TEMPLATE.replace(
        "{topology_file}",
        str(Path(topology_file).resolve()),
    )


SUMMARIZER_SYSTEM_PROMPT = build_summarizer_system_prompt(DEFAULT_TOPOLOGY_FILE)


class SummarizerAgent:
    agent_name = "context-summarizer"

    def __init__(
        self,
        cwd: str | Path,
        topology_file: str | Path = DEFAULT_TOPOLOGY_FILE,
    ) -> None:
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
            system_prompt=build_summarizer_system_prompt(self.topology_file),
            tools={"type": "preset", "preset": "claude_code"},
            thinking={"type": "disabled"},
        )

    async def run(self, prompt: str) -> str:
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

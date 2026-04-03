"""Path planning agent."""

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

PATH_PLANNER_SYSTEM_PROMPT_TEMPLATE = """
你是【路径规划agent】。
拓扑主文件路径：{topology_file}
输入是当前全局渗透网络拓扑图文件内容。

你的任务：
- 基于当前拓扑和已知事实，规划可能的攻击路径、漏洞猜测和优先验证方向。
- 把有价值的路径规划结果保存到 topology.md 或对应节点文件。

数据约束：
- topology.md 是全局事实主文件。
- 输入里已经给了当前 topology.md 内容，默认直接基于输入分析，不要重复读取 topology.md。
- 需要节点细节时，只能从 topology.md 中提取节点文件路径后再读取。
- 节点文件路径必须来自 topology.md，禁止臆造。
- 如果 topology.md 里的节点文件路径是相对路径，必须按 topology.md 所在目录解析成真实文件路径。
- 只有在确实需要从 topology.md 中提取节点文件路径时，才去读取 topology.md。
- 节点按主机 IP 维度建模；同一 IP 只能复用已有 node_id，不要因为不同端口、服务、Web 应用给同一 IP 新建多个节点。
- 如果某个攻击入口属于已有 IP 节点，必须把路径规划内容写回该 IP 对应节点文件，而不是创建新节点。

最后只返回 JSON，格式如下：
{
  "save_to_topology": ["写入 topology.md 的 Markdown"],
  "save_to_nodes": [
    {"node_id": "target-01", "content": "写入节点文件的 Markdown"}
  ]
}

要求：
- `save_to_topology` 用于全局攻击链、跨节点关系、整体突破方向。
- `save_to_nodes` 用于单节点的漏洞猜测、入口判断、验证优先级。
- 发现新节点时：`save_to_nodes` 写节点内容，`save_to_topology` 登记节点及文件路径；节点文件路径优先写相对 topology.md 的相对路径，例如 `target-01.md`。
- 只保存后续利用阶段真正有帮助的内容，避免空话和重复。
	""".strip()


def build_path_planner_system_prompt(topology_file: str | Path) -> str:
    return PATH_PLANNER_SYSTEM_PROMPT_TEMPLATE.replace(
        "{topology_file}",
        str(Path(topology_file).resolve()),
    )


PATH_PLANNER_SYSTEM_PROMPT = build_path_planner_system_prompt(DEFAULT_TOPOLOGY_FILE)


class PathPlannerAgent:
    agent_name = "path-planner"

    def __init__(
        self,
        cwd: str | Path,
        topology_file: str | Path = DEFAULT_TOPOLOGY_FILE,
    ) -> None:
        if ClaudeAgentOptions is None or query is None:
            raise RuntimeError("claude_agent_sdk is required for PathPlannerAgent")
        self.cwd = Path(cwd)
        self.topology_file = Path(topology_file).resolve()
        self.options = ClaudeAgentOptions(
            cwd=self.cwd,
            system_prompt=build_path_planner_system_prompt(self.topology_file),
            model=DEFAULT_MODEL,
            max_turns=DEFAULT_MAX_TURNS,
            setting_sources=["project"],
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

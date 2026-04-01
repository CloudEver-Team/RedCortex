"""Context summarizer agent."""

from __future__ import annotations

import json

from src.agents.common import BaseSkillAgent, default_workdir

SUMMARIZER_START_DIR = default_workdir("claude_code_summarize")

SUMMARIZER_SYSTEM_PROMPT = """
你是【精简上下文agent】。
输入是网络拓扑图文件和节点信息文件。
你的任务是只保留真正有价值的信息，并输出压缩后的拓扑文件内容和节点信息文件内容。
Claude 的工作目录、skill、MCP、项目记忆都来自当前启动目录。

只返回 JSON，格式如下：
{
  "topology_content": "精简后的拓扑 Markdown",
  "node_contents": [
    {"node_id": "web-01", "content": "精简后的该节点 Markdown"}
  ],
  "summary": "本轮精简上下文总结"
}
""".strip()


class SummarizerAgent(BaseSkillAgent):
    agent_id = "context-summarizer"

    def __init__(self) -> None:
        super().__init__(
            agent_id=self.agent_id,
            system_prompt=SUMMARIZER_SYSTEM_PROMPT,
            cwd=SUMMARIZER_START_DIR,
        )

    def mock_response(self, prompt: str) -> str:
        return json.dumps(
            {
                "topology_content": "",
                "node_contents": [],
                "summary": "Mock summarizer kept the current Markdown files unchanged.",
            },
            ensure_ascii=False,
        )

"""Path planning agent."""

from __future__ import annotations

import json

from src.agents.common import BaseChatAgent, extract_node_ids

PATH_PLANNER_SYSTEM_PROMPT = """
你是【路径规划agent】。
输入是网络拓扑图文件内容，以及按需读取的节点信息文件内容。
节点信息文件只包含当前工作流按需读取到的部分节点。
你的任务是输出可能的漏洞猜测，并把这些猜测保存到节点信息文件或者网络拓扑图文件。

只返回 JSON，格式如下：
{
  "summary": "本轮路径规划结论",
  "save_to_topology": ["需要追加到拓扑文件中的 Markdown 内容"],
  "save_to_nodes": [
    {"node_id": "web-01", "content": "需要追加到该节点文件中的 Markdown 内容"}
  ]
}
""".strip()


class PathPlannerAgent(BaseChatAgent):
    agent_id = "path-planner"

    def __init__(self) -> None:
        super().__init__(agent_id=self.agent_id, system_prompt=PATH_PLANNER_SYSTEM_PROMPT)

    def mock_response(self, prompt: str) -> str:
        node_ids = extract_node_ids(prompt)
        node_updates = []
        for node_id in node_ids[:2]:
            node_updates.append(
                {
                    "node_id": node_id,
                    "content": "## 可能的漏洞猜测\n- 这里记录路径规划阶段提出的模拟漏洞猜测。\n- 后续可交给漏洞利用群继续验证。",
                }
            )
        return json.dumps(
            {
                "summary": "Mock 路径规划阶段已输出可能的漏洞猜测。",
                "save_to_topology": [
                    "## 路径规划结果\n已基于当前拓扑和节点文件生成一轮可能的漏洞猜测。"
                ],
                "save_to_nodes": node_updates,
            },
            ensure_ascii=False,
        )

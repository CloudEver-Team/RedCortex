"""Information gathering agents."""

from __future__ import annotations

import json

from src.agents.common import BaseChatAgent, BaseSkillAgent, NamedTaskWorkerMixin, default_workdir, extract_node_ids, has_worker_results

EXPLORE_START_DIR = default_workdir("claude_code_explore")

INFORMATION_GATHERING_MAIN_PROMPT = """
你是【信息收集主agent】。
输入是当前网络拓扑图文件内容，以及已经拿到的信息收集子agent结果。

你的职责只有两种：
1. 如果已经有价值信息需要保留：把信息保存到网络拓扑图文件内容或者某些节点信息文件。
2. 如果当前信息仍不够：继续规划下一轮信息收集子agent任务。

你必须只返回 JSON，格式如下：
{
  "decision": "save" | "plan",
  "has_valuable_information": true | false,
  "save_to_topology": ["需要追加到拓扑文件中的 Markdown 内容"],
  "save_to_nodes": [
    {"node_id": "web-01", "content": "需要追加到该节点信息文件中的 Markdown 内容"}
  ],
  "worker_agent_names": ["子agent名字1", "子agent名字2"],
  "worker_task_descriptions": ["任务描述1", "任务描述2"],
  "summary": "主agent对本轮结果的简要判断"
}

要求：
- 如果 decision 是 "save"，就不要再安排 worker，并且 has_valuable_information 应为 true。
- 如果 decision 是 "plan"，就不要输出保存内容，并且 has_valuable_information 应为 false。
- worker_agent_names 和 worker_task_descriptions 必须一一对应。
- 只有在确实有值得留存的事实、线索、证据时才使用 save。
""".strip()

INFORMATION_GATHERING_WORKER_PROMPT = """
你是【信息收集子agent】。
Claude 的工作目录、skill、MCP、项目记忆都来自当前启动目录。
输入只有任务描述。你需要根据任务描述执行信息收集，并返回结构化结果。
输出是对应的信息收集结果。只返回 JSON。
""".strip()


class ExplorerAgent(BaseChatAgent):
    agent_id = "information-gathering-main"

    def __init__(self) -> None:
        super().__init__(agent_id=self.agent_id, system_prompt=INFORMATION_GATHERING_MAIN_PROMPT)

    def mock_response(self, prompt: str) -> str:
        node_ids = extract_node_ids(prompt)
        target_node_id = node_ids[0] if node_ids else "web-01"
        if has_worker_results(prompt):
            return json.dumps(
                {
                    "decision": "save",
                    "has_valuable_information": True,
                    "save_to_topology": [
                        "## 信息收集主agent结论\n已完成一轮信息收集，当前拓扑中已识别出值得保留的节点侧上下文。"
                    ],
                    "save_to_nodes": [
                        {
                            "node_id": target_node_id,
                            "content": "## 信息收集结果\n- 已完成一轮模拟信息收集。\n- 建议继续结合路径规划阶段的猜测做更聚焦的分析。",
                        }
                    ],
                    "worker_agent_names": [],
                    "worker_task_descriptions": [],
                    "summary": "Mock 信息收集主agent认为当前已有值得保留的信息。",
                },
                ensure_ascii=False,
            )

        return json.dumps(
            {
                "decision": "plan",
                "has_valuable_information": False,
                "save_to_topology": [],
                "save_to_nodes": [],
                "worker_agent_names": [
                    "surface-reader",
                    "node-file-reviewer",
                ],
                "worker_task_descriptions": [
                    "阅读网络拓扑图文件，梳理当前拓扑中的关键节点、边关系和明显的可疑区域。",
                    "逐个查看需要关注的节点信息文件，补充功能点、服务暴露面和证据线索。",
                ],
                "summary": "Mock 信息收集主agent需要先派发子任务。",
            },
            ensure_ascii=False,
        )


class ExplorerWorkerAgent(NamedTaskWorkerMixin, BaseSkillAgent):
    agent_id = "information-gathering-worker"

    def __init__(self) -> None:
        super().__init__(
            agent_id=self.agent_id,
            system_prompt=INFORMATION_GATHERING_WORKER_PROMPT,
            cwd=EXPLORE_START_DIR,
        )

    def mock_response(self, prompt: str) -> str:
        return json.dumps(
            {
                "task_status": "completed",
                "summary": "Mock information gathering completed.",
                "findings": [
                    "发现了需要保留到节点文件的上下文信息。",
                ],
                "artifacts": [],
            },
            ensure_ascii=False,
        )

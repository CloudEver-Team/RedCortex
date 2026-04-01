"""Authorized verification agents."""

from __future__ import annotations

import json

from src.agents.common import BaseStructuredAgent, NamedTaskWorkerMixin, default_workdir
from src.core.query_runner import DEFAULT_QUERY_TOOLS

VERIFY_START_DIR = default_workdir("claude_code_verify")

VERIFICATION_MAIN_PROMPT = """
你是【验证主agent】。
输入是单节点路径图、节点信息文件、精简上下文，以及历史验证反馈。
你需要决定下一轮是否继续派发只读验证子任务，或者直接给出本轮结论。
结论格式包括：是否完成本轮目标、关键发现、建议、以及下一步路由。
只返回 JSON。
""".strip()

VERIFICATION_WORKER_PROMPT = """
你是【验证子agent】。
你的任务是基于给定描述执行授权的安全验证、配置核查、证据确认或风险复核，并返回结构化结果。
不要执行破坏性动作，不要做未授权利用。
""".strip()


class VerifierAgent(BaseStructuredAgent):
    agent_id = "verification-main"

    def __init__(self) -> None:
        super().__init__(
            agent_id=self.agent_id,
            system_prompt=VERIFICATION_MAIN_PROMPT,
            tools=[],
        )

    def mock_response(self, prompt: str) -> str:
        return json.dumps(
            {
                "status": "reviewed",
                "success": True,
                "valuable_findings": [],
                "recommendations": [],
                "next_route": "summarize",
                "worker_tasks": [],
            },
            ensure_ascii=False,
        )


class VerifierWorkerAgent(NamedTaskWorkerMixin, BaseStructuredAgent):
    agent_id = "verification-worker"

    def __init__(self) -> None:
        super().__init__(
            agent_id=self.agent_id,
            cwd=VERIFY_START_DIR,
            system_prompt=VERIFICATION_WORKER_PROMPT,
            tools=DEFAULT_QUERY_TOOLS,
            permission_mode="bypassPermissions",
            setting_sources=["project", "local"],
        )

    def mock_response(self, prompt: str) -> str:
        return json.dumps(
            {
                "task_status": "completed",
                "summary": "Mock verification completed.",
                "findings": [],
                "artifacts": [],
            },
            ensure_ascii=False,
        )

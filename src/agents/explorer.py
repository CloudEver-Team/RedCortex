"""Information gathering agents."""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any, Dict, Optional

from dotenv import load_dotenv

from src.core.query_runner import log_agent_message, log_agent_output

try:
    from claude_agent_sdk import AssistantMessage, ClaudeAgentOptions, ResultMessage, query
except ImportError:  # pragma: no cover - optional runtime dependency
    AssistantMessage = ResultMessage = query = ClaudeAgentOptions = None


logger = logging.getLogger(__name__)

PROJECT_ROOT = Path("/opt/tecent_penetration_simple")
LEGACY_PROJECT_ROOT = Path("/opt/tecent_penetration")

for env_file in (PROJECT_ROOT / ".env", LEGACY_PROJECT_ROOT / ".env"):
    if env_file.exists():
        load_dotenv(env_file)

if os.getenv("DEEPSEEK_API_KEY"):
    os.environ.setdefault("ANTHROPIC_BASE_URL", "https://api.deepseek.com/anthropic")
    os.environ.setdefault("ANTHROPIC_AUTH_TOKEN", os.environ["DEEPSEEK_API_KEY"])
    os.environ.setdefault("ANTHROPIC_MODEL", "deepseek-chat")

DEFAULT_MODEL = os.getenv("ANTHROPIC_MODEL") or "deepseek-chat"
DEFAULT_MAX_TURNS = 50

INFORMATION_GATHERING_MAIN_PROMPT = """
你是【信息收集主agent】。
拓扑主文件路径：/opt/tecent_penetration_simple/src/file/topology.md
输入包括：当前全局渗透网络拓扑图文件内容 + 已有子agent结果。

你的决策只有两种：
1. "save"：信息已足够，输出需要保存的内容。
2. "plan"：信息不足，输出下一轮子agent任务。

数据约束：
- topology.md 是全局事实主文件。
- 需要节点细节时，只能从 topology.md 提取节点文件路径后再读取。
- 节点文件路径必须来自 topology.md，禁止臆造。

最后只返回 JSON，使用以下结构：
{
  "decision": "save" | "plan",
  "save_to_topology": ["写入 topology.md 的 Markdown"],
  "save_to_nodes": [
    {"node_id": "target-01", "content": "写入节点文件的 Markdown"}
  ],
  "worker_agent_names": ["子agent1", "子agent2"],
  "worker_task_descriptions": ["任务1", "任务2"]
}

要求：
- decision="save"：worker_* 为空；save_to_topology/save_to_nodes 至少一项非空。
- decision="plan"：save_to_topology/save_to_nodes 为空；worker_agent_names 与 worker_task_descriptions 一一对应且至少 1 条。
- 只有确实有可留存事实、线索、证据时才用 save。
- 发现新节点时：`save_to_nodes` 写节点内容，`save_to_topology` 登记节点及文件路径。
- worker_agent_names 只能从下列集合选择：
  - IG-01-asset-recon-discovery: 资产发现、暴露面盘点、外部侦察
  - IG-02-traffic-protocol-analysis: 流量与协议分析（DNS/HTTP/TLS/NetFlow/Zeek）
  - IG-03-log-forensics-hunting: 日志分析、取证调查、威胁狩猎
  - IG-04-config-baseline-audit: 配置审计、基线核查、权限与策略评估
  - IG-05-threat-modeling-intel: 威胁建模与情报整理
""".strip()

class ExplorerAgent:
    agent_id = "information-gathering-main"

    def __init__(self, cwd: str | Path) -> None:
        if ClaudeAgentOptions is None or query is None:
            raise RuntimeError("claude_agent_sdk is required for ExplorerAgent")
        self.cwd = Path(cwd)
        self.options = ClaudeAgentOptions(
            cwd=self.cwd,
            system_prompt=INFORMATION_GATHERING_MAIN_PROMPT,
            model=DEFAULT_MODEL,
            max_turns=DEFAULT_MAX_TURNS,
            setting_sources=["project"],
        )

    async def run(self, prompt: str) -> str:
        response_text = ""
        try:
            async for message in query(prompt=prompt, options=self.options):
                log_agent_message(self.agent_id, message)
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
            logger.exception("Agent %s failed while processing prompt", self.agent_id)
            raise

        if not response_text.strip():
            raise RuntimeError(f"Agent {self.agent_id} returned no assistant text")

        log_agent_output(self.agent_id, response_text)
        return response_text


class ExplorerWorkerAgent:
    agent_id = "information-gathering-worker"

    def __init__(
        self,
        cwd: str | Path,
        cwd_by_agent_name: Dict[str, str | Path] | None = None,
    ) -> None:
        if ClaudeAgentOptions is None or query is None:
            raise RuntimeError("claude_agent_sdk is required for ExplorerWorkerAgent")
        self.cwd_by_agent_name = {
            name: Path(path)
            for name, path in (cwd_by_agent_name or {}).items()
        }

    async def run_named_task(
        self,
        task_description: str,
        *,
        agent_name: str = "",
        context: Optional[Dict[str, Any]] = None,
    ) -> str:
        if not agent_name:
            raise ValueError("information gathering worker task requires agent_name")
        task_cwd = self.cwd_by_agent_name.get(agent_name)
        if task_cwd is None:
            raise ValueError(f"unknown information gathering subagent: {agent_name}")

        task_options = ClaudeAgentOptions(
            cwd=task_cwd,
            model=DEFAULT_MODEL,
            max_turns=DEFAULT_MAX_TURNS,
            permission_mode="bypassPermissions",
            setting_sources=["project"],
        )

        pieces = []
        pieces.append(f"子agent身份: {agent_name}")
        pieces.append(task_description.strip())
        if context:
            pieces.append(f"\nContext:\n{context}")
        prompt = "\n".join(piece for piece in pieces if piece)

        response_text = ""
        try:
            async for message in query(prompt=prompt, options=task_options):
                log_agent_message(self.agent_id, message)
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
            logger.exception(
                "Agent %s failed while processing named task for %s",
                self.agent_id,
                agent_name,
            )
            raise

        if not response_text.strip():
            raise RuntimeError(
                f"Agent {self.agent_id} returned no assistant text for {agent_name}"
            )

        log_agent_output(self.agent_id, response_text)
        return response_text

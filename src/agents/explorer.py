"""信息收集阶段主/子 agent 封装：主 agent 负责决策，worker agent 负责执行具体侦察任务。"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any, Dict, Optional

from dotenv import load_dotenv

from src.core.project_paths import LEGACY_PROJECT_ROOT, PROJECT_ROOT
from src.core.query_runner import log_agent_message
from src.core.run_events import emit_workflow_progress

try:
    from claude_agent_sdk import AssistantMessage, ClaudeAgentOptions, ResultMessage, query
except ImportError:  # pragma: no cover - optional runtime dependency
    AssistantMessage = ResultMessage = query = ClaudeAgentOptions = None


logger = logging.getLogger(__name__)

# 优先加载当前项目 .env，同时兼容旧仓库同级目录下的 .env，降低迁移成本。
for env_file in (PROJECT_ROOT / ".env", LEGACY_PROJECT_ROOT / ".env"):
    if env_file.exists():
        load_dotenv(env_file)

# 如果只配置了 DEEPSEEK_API_KEY，就自动补 Anthropic 兼容网关变量，减少部署侧重复配置。
if os.getenv("DEEPSEEK_API_KEY"):
    os.environ.setdefault("ANTHROPIC_BASE_URL", "https://api.deepseek.com/anthropic")
    os.environ.setdefault("ANTHROPIC_AUTH_TOKEN", os.environ["DEEPSEEK_API_KEY"])
    os.environ.setdefault("ANTHROPIC_MODEL", "deepseek-chat")

DEFAULT_MODEL = os.getenv("ANTHROPIC_MODEL") or "deepseek-chat"
DEFAULT_MAX_TURNS = 50
DEFAULT_TOPOLOGY_FILE = PROJECT_ROOT / "src" / "file" / "topology.md"

# 信息收集主 agent 的系统提示词模板，topology_file 会在实例化时替换成当前任务真实路径。
INFORMATION_GATHERING_MAIN_PROMPT_TEMPLATE = """
你是【信息收集主agent】。
拓扑主文件路径：{topology_file}
输入包括：当前全局渗透网络拓扑图文件内容 + 已有子agent结果。

你的决策只有两种：
1. "collect"：调用每个信息收集子agent并下发任务，收集新增有效信息。
2. "save"：信息已足够，输出需要保存的内容。

数据约束：
- topology.md 是全局事实主文件。
- 输入里已经给了当前 topology.md 内容，默认直接基于输入分析，不要重复读取 topology.md。
- 需要节点细节时，只能从 topology.md 提取节点文件路径后再读取。
- 节点文件路径必须来自 topology.md，禁止臆造。
- 如果 topology.md 里的节点文件路径是相对路径，必须按 topology.md 所在目录解析成真实文件路径。
- 只有在确实需要从 topology.md 中提取节点文件路径时，才去读取 topology.md。
- 节点按主机 IP 维度建模；同一 IP 只能复用已有 node_id，不要因为不同端口、服务、Web 应用给同一 IP 新建多个节点。
- 如果发现的新服务/新端口仍属于已有 IP 节点，必须追加到该 IP 对应节点文件，而不是创建新节点。

最后只返回 JSON，使用以下结构：
{
    "decision": "save" | "collect",
  "save_to_topology": ["写入 topology.md 的 Markdown"],
  "save_to_nodes": [
    {"node_id": "target-01", "content": "写入节点文件的 Markdown"}
  ],
  "worker_agent_names": ["子agent1", "子agent2"],
  "worker_task_descriptions": ["任务1", "任务2"]
}

要求：
- decision="save"：worker_* 为空；save_to_topology/save_to_nodes 至少一项非空。
- decision="collect"：save_to_topology/save_to_nodes 为空；必须调用每个子agent；worker_agent_names 与 worker_task_descriptions 一一对应。
- decision="collect" 时，worker_agent_names 必须完整覆盖下列 5 个且各出现 1 次：IG-01, IG-02, IG-03, IG-04, IG-05。
- decision="collect" 时，worker_task_descriptions 必须给出 5 条非空任务描述，并与 5 个子agent按顺序一一对应。
- 主agent下达任务时，任务描述必须具体可执行，至少包含：目标对象/范围、要执行的动作、预期产出证据。
- "有效信息" 指可被复核的事实、证据、线索（如资产指纹、开放端口、协议特征、日志IOC、配置风险、威胁情报关联），不得包含猜测。
- 只有确实有可留存事实、线索、证据时才用 save。
- 发现新节点时：`save_to_nodes` 写节点内容，`save_to_topology` 登记节点及文件路径；节点文件路径优先写相对 topology.md 的相对路径，例如 `target-01.md`。

5个子agent职责与作用：
- worker_agent_names 只能从下列集合选择：
    - IG-01-asset-recon-discovery: 负责资产发现、暴露面盘点、外部侦察；作用是产出可访问资产清单、端口/服务指纹、潜在入口点。
    - IG-02-traffic-protocol-analysis: 负责流量与协议分析（DNS/HTTP/TLS/NetFlow/Zeek）；作用是识别通信模式、异常协议行为与可疑交互链路。
    - IG-03-log-forensics-hunting: 负责日志分析、取证调查、威胁狩猎；作用是产出可复核 IOC、时间线、异常事件关联证据。
    - IG-04-config-baseline-audit: 负责配置审计、基线核查、权限与策略评估；作用是识别高风险配置、权限缺陷与策略偏差。
    - IG-05-threat-modeling-intel: 负责威胁建模与情报整理；作用是形成攻击路径假设、威胁优先级与情报关联结论。
	""".strip()


def build_information_gathering_main_prompt(topology_file: str | Path) -> str:
    """把 topology.md 绝对路径注入主 agent 系统提示词，避免模型读错任务目录。"""
    return INFORMATION_GATHERING_MAIN_PROMPT_TEMPLATE.replace(
        "{topology_file}",
        str(Path(topology_file).resolve()),
    )


INFORMATION_GATHERING_MAIN_PROMPT = build_information_gathering_main_prompt(
    DEFAULT_TOPOLOGY_FILE
)

class ExplorerAgent:
    """信息收集主 agent：根据 topology 和 worker 历史结果决定“继续收集”还是“保存事实”。"""

    agent_name = "information-gathering-main"

    def __init__(
        self,
        cwd: str | Path,
        topology_file: str | Path = DEFAULT_TOPOLOGY_FILE,
    ) -> None:
        """构造 Claude SDK 调用参数；主 agent 使用当前任务专属 runtime 目录和拓扑文件路径。"""
        if ClaudeAgentOptions is None or query is None:
            raise RuntimeError("claude_agent_sdk is required for ExplorerAgent")
        self.cwd = Path(cwd)
        self.topology_file = Path(topology_file).resolve()
        self.options = ClaudeAgentOptions(
            cwd=self.cwd,
            system_prompt=build_information_gathering_main_prompt(self.topology_file),
            model=DEFAULT_MODEL,
            max_turns=DEFAULT_MAX_TURNS,
            setting_sources=["project"],
            thinking={"type": "disabled"},
        )

    async def run(self, prompt: str) -> str:
        """执行一次主 agent 推理，消费流式消息并提取最后一段非空 Assistant 文本。"""
        response_text = ""
        try:
            async for message in query(prompt=prompt, options=self.options):
                # 每条流式消息都先进入统一日志链路，便于 Web UI 实时展示和事后审计。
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
                    # ResultMessage 表示本次 query 流结束，后续不再继续读取。
                    break
        except Exception:
            logger.exception("Agent %s failed while processing prompt", self.agent_name)
            raise

        if not response_text.strip():
            raise RuntimeError(f"Agent {self.agent_name} returned no assistant text")

        return response_text


class ExplorerWorkerAgent:
    """信息收集 worker agent：按子 agent 名称切换到各自 runtime 沙箱执行任务。"""

    agent_name = "information-gathering-worker"

    def __init__(
        self,
        cwd: str | Path,
        cwd_by_agent_name: Dict[str, str | Path] | None = None,
    ) -> None:
        """保存 IG 子 agent 名称到运行目录的映射，后续按 agent_name 精确派发。"""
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
        """用指定 IG 子 agent 身份执行一条任务，并返回该 worker 的最终文本输出。"""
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
            thinking={"type": "disabled"},
        )

        pieces = []
        pieces.append(f"子agent身份: {agent_name}")
        pieces.append(task_description.strip())
        if context:
            pieces.append(f"\nContext:\n{context}")
        # prompt 显式带上子 agent 身份，避免同一 worker 封装在不同 runtime 下语境混淆。
        prompt = "\n".join(piece for piece in pieces if piece)

        response_text = ""
        try:
            emit_workflow_progress("node_started", agent_name=agent_name)
            async for message in query(prompt=prompt, options=task_options):
                log_agent_message(agent_name, message)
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
            emit_workflow_progress("node_completed", agent_name=agent_name, data={"status": "error"})
            logger.exception(
                "Agent %s failed while processing named task for %s",
                self.agent_name,
                agent_name,
            )
            raise

        if not response_text.strip():
            emit_workflow_progress("node_completed", agent_name=agent_name, data={"status": "error"})
            raise RuntimeError(
                f"Agent {self.agent_name} returned no assistant text for {agent_name}"
            )

        emit_workflow_progress("node_completed", agent_name=agent_name, data={"status": "done"})
        return response_text

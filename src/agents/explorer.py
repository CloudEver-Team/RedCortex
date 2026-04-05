"""信息收集阶段主/子 agent 封装：主 agent 负责决策，worker agent 负责执行具体侦察任务。"""

from __future__ import annotations

import logging
import traceback
from pathlib import Path
from typing import Any, Dict, Optional

from src.core.config import DEFAULT_MAX_TURNS, DEFAULT_MODEL
from src.core.knowledge_tool import (
    build_knowledge_tool_guidance,
    get_knowledge_mcp_server,
)
from src.agents.prompt_loader import render_runtime_prompt
from src.core.project_paths import DEFAULT_RUNTIME_DIR, PROJECT_ROOT
from src.core.query_runner import log_agent_message
from src.core.run_events import emit_agent_output, emit_workflow_progress
from src.core.worker_runtime import EXPLORE_WORKERS

try:
    from claude_agent_sdk import AssistantMessage, ClaudeAgentOptions, ResultMessage, query
except ImportError:  # pragma: no cover - optional runtime dependency
    AssistantMessage = ResultMessage = query = ClaudeAgentOptions = None


logger = logging.getLogger(__name__)

DEFAULT_PROMPT_FILE = DEFAULT_RUNTIME_DIR / "claude_code_explore" / "system_prompt.md"
DEFAULT_TOPOLOGY_FILE = PROJECT_ROOT / "src" / "file" / "topology.md"
EXPLORE_WORKER_AGENT_NAMES = "\n".join(
    f"- {agent_name}: {worker_config['description']}"
    for agent_name, worker_config in EXPLORE_WORKERS.items()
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
        prompt_file = self.cwd / "system_prompt.md"
        if not prompt_file.is_file():
            prompt_file = DEFAULT_PROMPT_FILE
        self.options = ClaudeAgentOptions(
            cwd=self.cwd,
            system_prompt=render_runtime_prompt(
                prompt_file,
                {
                    "topology_file": str(self.topology_file),
                    "worker_agent_names": EXPLORE_WORKER_AGENT_NAMES,
                },
            ),
            model=DEFAULT_MODEL,
            max_turns=DEFAULT_MAX_TURNS,
            setting_sources=["project"],
           # thinking={"type": "disabled"},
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
            emit_agent_output(self.agent_name, traceback.format_exc().rstrip())
            logger.exception("Agent %s failed while processing prompt", self.agent_name)
            raise

        if not response_text.strip():
            emit_agent_output(
                self.agent_name,
                f"RuntimeError: Agent {self.agent_name} returned no assistant text",
            )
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
            mcp_servers={"knowledge": get_knowledge_mcp_server()},
            setting_sources=["project"],
           # thinking={"type": "disabled"},
        )

        pieces = []
        pieces.append(f"子agent身份: {agent_name}")
        pieces.append(build_knowledge_tool_guidance())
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
            emit_agent_output(agent_name, traceback.format_exc().rstrip())
            emit_workflow_progress("node_completed", agent_name=agent_name, data={"status": "error"})
            logger.exception(
                "Agent %s failed while processing named task for %s",
                self.agent_name,
                agent_name,
            )
            raise

        if not response_text.strip():
            emit_agent_output(
                agent_name,
                f"RuntimeError: Agent {self.agent_name} returned no assistant text for {agent_name}",
            )
            emit_workflow_progress("node_completed", agent_name=agent_name, data={"status": "error"})
            raise RuntimeError(
                f"Agent {self.agent_name} returned no assistant text for {agent_name}"
            )

        emit_workflow_progress("node_completed", agent_name=agent_name, data={"status": "done"})
        return response_text

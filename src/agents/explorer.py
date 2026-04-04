"""信息收集阶段主/子 agent 封装：主 agent 负责决策，worker agent 负责执行具体侦察任务。"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any, Dict, Optional

from dotenv import load_dotenv

from src.agents.prompt_loader import render_runtime_prompt
from src.core.project_paths import DEFAULT_RUNTIME_DIR, LEGACY_PROJECT_ROOT, PROJECT_ROOT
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
DEFAULT_PROMPT_DIR = DEFAULT_RUNTIME_DIR / "claude_code_explore"
DEFAULT_PROMPT_FILE = DEFAULT_PROMPT_DIR / "system_prompt.md"
DEFAULT_TOPOLOGY_FILE = PROJECT_ROOT / "src" / "file" / "topology.md"

# 信息收集主 agent 的系统提示词模板，topology_file 会在实例化时替换成当前任务真实路径。
INFORMATION_GATHERING_MAIN_PROMPT_TEMPLATE = DEFAULT_PROMPT_FILE.read_text(
    encoding="utf-8"
).strip()


def build_information_gathering_main_prompt(
    topology_file: str | Path,
    prompt_dir: str | Path = DEFAULT_PROMPT_DIR,
) -> str:
    """把 topology.md 绝对路径注入主 agent 系统提示词，避免模型读错任务目录。"""
    prompt_file = Path(prompt_dir) / "system_prompt.md"
    if not prompt_file.is_file():
        prompt_file = DEFAULT_PROMPT_FILE
    return render_runtime_prompt(
        prompt_file,
        topology_file=Path(topology_file).resolve(),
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
            system_prompt=build_information_gathering_main_prompt(
                self.topology_file,
                self.cwd,
            ),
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

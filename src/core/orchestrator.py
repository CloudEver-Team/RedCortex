"""工作流总编排器：串联信息收集、路径规划、漏洞利用、上下文精简四个阶段。"""

from __future__ import annotations

import json
import logging
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any, Dict

from src.agents.exploiter import ExploiterAgent, ExploiterWorkerAgent
from src.agents.explorer import ExplorerAgent, ExplorerWorkerAgent
from src.agents.path_planner import PathPlannerAgent
from src.agents.summarizer import SummarizerAgent
from src.core.project_paths import (
    DEFAULT_INPUT_DIR,
    DEFAULT_RUNTIME_DIR,
    PROJECT_ROOT,
)
from src.core.run_events import emit_workflow_progress
from src.core.topology_loader import read_text_file
from src.core.workflows import (
    run_context_summarization,
    run_exploitation_group,
    run_information_gathering_group,
    run_path_planning,
)

logger = logging.getLogger(__name__)
DEFAULT_PROJECT_ROOT = PROJECT_ROOT


class SystemOrchestrator:
    """按“topology -> 信息收集 -> 路径规划 -> 漏洞利用 -> 上下文精简”的顺序执行一整轮。"""

    def __init__(
        self,
        input_dir: str | Path = DEFAULT_INPUT_DIR,
        runtime_dir: str | Path = DEFAULT_RUNTIME_DIR,
    ) -> None:
        """初始化本轮工作目录、runtime 沙箱目录，以及各阶段主/子 agent 实例。"""
        self.project_root = DEFAULT_PROJECT_ROOT
        self.input_dir = Path(input_dir).resolve()
        # topology.md 是主事实文件；每个节点明细都放在 input_dir 下的 {node_id}.md。
        self.topology_file = (self.input_dir / "topology.md").resolve()
        self.data_dir = self.project_root / "data"
        self.logs_dir = self.project_root / "logs"
        self.runtime_dir = Path(runtime_dir).resolve()
        if (
            self.runtime_dir != DEFAULT_RUNTIME_DIR.resolve()
            and not self.runtime_dir.exists()
            and DEFAULT_RUNTIME_DIR.exists()
        ):
            # Web 新任务会有自己独立 runtime 目录，首次创建时从默认 runtime 模板复制一份。
            shutil.copytree(DEFAULT_RUNTIME_DIR, self.runtime_dir)
        self.explore_runtime_dir = self.runtime_dir / "claude_code_explore"
        self.path_plan_runtime_dir = self.runtime_dir / "claude_code_path_plan"
        self.exploit_runtime_dir = self.runtime_dir / "claude_code_exploit"
        self.summarize_runtime_dir = self.runtime_dir / "claude_code_summarize"
        self.verify_runtime_dir = self.runtime_dir / "claude_code_verify"
        # 信息收集 worker 按角色拆成 5 个独立 Claude 项目目录，避免上下文/工具配置互相污染。
        self.explore_worker_runtime_dirs = {
            "IG-01-asset-recon-discovery": self.runtime_dir / "claude_code_explore1",
            "IG-02-important-field-extraction": self.runtime_dir / "claude_code_explore2",
            "IG-03-log-forensics-hunting": self.runtime_dir / "claude_code_explore3",
            "IG-04-config-baseline-audit": self.runtime_dir / "claude_code_explore4",
            "IG-05-threat-modeling-intel": self.runtime_dir / "claude_code_explore5",
        }
        # 漏洞利用 worker 也按角色拆沙箱目录，方便每类 agent 使用各自专属 CLAUDE.md 和 MCP 配置。
        self.exploit_worker_runtime_dirs = {
            "EX-01-web-api-exploitation": self.runtime_dir / "claude_code_exploit1",
            "EX-02-authz-session-bypass": self.runtime_dir / "claude_code_exploit2",
            "EX-03-cloud-container-exploitation": self.runtime_dir / "claude_code_exploit3",
            "EX-04-ad-lateral-privesc": self.runtime_dir / "claude_code_exploit4",
            "EX-05-redteam-initialaccess-c2": self.runtime_dir / "claude_code_exploit5",
        }

        for path in (
            self.input_dir,
            self.logs_dir,
            self.runtime_dir,
            self.explore_runtime_dir,
            self.path_plan_runtime_dir,
            self.exploit_runtime_dir,
            self.summarize_runtime_dir,
            self.verify_runtime_dir,
            *self.explore_worker_runtime_dirs.values(),
            *self.exploit_worker_runtime_dirs.values(),
        ):
            # 启动前把所有必需目录建好，后续读写文件和 SDK 启动都不用再做存在性判断。
            path.mkdir(parents=True, exist_ok=True)

        # 主 agent 负责规划/归纳；worker agent 负责按主 agent 下发的具体任务进入角色沙箱执行。
        self.explorer = ExplorerAgent(
            cwd=self.explore_runtime_dir,
            topology_file=self.topology_file,
        )
        self.explorer_worker = ExplorerWorkerAgent(
            cwd=self.explore_runtime_dir,
            cwd_by_agent_name=self.explore_worker_runtime_dirs,
        )
        self.path_planner = PathPlannerAgent(
            cwd=self.path_plan_runtime_dir,
            topology_file=self.topology_file,
        )
        self.exploiter = ExploiterAgent(
            cwd=self.exploit_runtime_dir,
            topology_file=self.topology_file,
        )
        self.exploiter_worker = ExploiterWorkerAgent(
            cwd=self.exploit_runtime_dir,
            cwd_by_agent_name=self.exploit_worker_runtime_dirs,
        )
        self.summarizer = SummarizerAgent(
            cwd=self.summarize_runtime_dir,
            topology_file=self.topology_file,
        )
        # 只统计编排器自身打出的阶段事件数，方便排障和回溯本轮执行轨迹。
        self.event_count = 0

    def _log_event(self, event_type: str, **payload: Any) -> None:
        """统一记录编排器级阶段事件，payload 序列化成 JSON 方便日志检索。"""
        self.event_count += 1
        logger.info(
            "orchestrator_event=%s payload=%s",
            event_type,
            json.dumps(
                {"timestamp": datetime.now().isoformat(), **payload},
                ensure_ascii=False,
                default=str,
            ),
        )

    def _write_text(self, path: Path, text: str) -> None:
        """覆盖写文本文件，并强制在文件末尾保留单个换行，减少 Markdown 黏连。"""
        path.write_text(text.rstrip() + "\n", encoding="utf-8")

    def _append_text(self, path: Path, text: str) -> None:
        """把非空文本追加到文件末尾；文件不存在时直接新建。"""
        payload = text.strip()
        if not payload:
            return
        if path.exists():
            current = read_text_file(path).rstrip()
            # 旧内容和新内容之间留一个空行，避免 Markdown 段落直接拼在一起。
            merged = f"{current}\n\n{payload}" if current else payload
        else:
            merged = payload
        self._write_text(path, merged)

    def _format_node_file_ref(self, node_file: Path) -> str:
        """尽量把节点文件转成相对 topology.md 的相对路径，便于写入拓扑文件后继续复用。"""
        try:
            return node_file.relative_to(self.topology_file.parent).as_posix()
        except ValueError:
            return str(node_file)

    async def run(self, topology_input: str) -> Dict[str, Any]:
        """执行一整轮四阶段工作流，并返回各阶段结构化结果和本轮是否已拿到 flag。"""
        target_text = topology_input.strip()
        if not target_text:
            raise ValueError("target input is empty")

        topology_file = self.topology_file
        target_node_name = "target-01"
        target_node_file = (self.input_dir / f"{target_node_name}.md").resolve()
        if not target_node_file.exists():
            # 首次运行时先创建默认目标节点文件，后续所有 agent 都有稳定的写入落点。
            node_seed = "\n".join(
                [
                    f"# Node: {target_node_name}",
                    "",
                    f"- node_name: {target_node_name}",
                    f"- target: {target_text}",
                ]
            )
            self._write_text(target_node_file, node_seed)
            emit_workflow_progress(
                "topology_node_created",
                agent_name="information-gathering-main",
                data={
                    "topology_node_id": target_node_name,
                    "node_file_path": str(target_node_file),
                },
            )
            emit_workflow_progress(
                "file_updated",
                agent_name="information-gathering-main",
                data={
                    "file_path": str(target_node_file),
                    "file_kind": "node",
                },
            )
        if not topology_file.exists():
            # 首次运行时初始化 topology.md，并登记默认目标节点文件引用。
            topology_seed = "\n".join(
                [
                    "# Target Topology",
                    "",
                    f"- target: {target_text}",
                    f"- target_node_file: {self._format_node_file_ref(target_node_file)}",
                ]
            )
            self._write_text(topology_file, topology_seed)
            emit_workflow_progress(
                "file_updated",
                agent_name="information-gathering-main",
                data={
                    "file_path": str(topology_file),
                    "file_kind": "topology",
                },
            )
        self._log_event("topology_loaded", topology_path=str(topology_file))
        topology_text = read_text_file(topology_file)

        # 阶段 1：信息收集主 agent 读拓扑和历史 worker 结果，决定保存事实还是继续派发 worker。
        emit_workflow_progress("node_started", agent_name="information-gathering-main")
        try:
            info_result = await run_information_gathering_group(
                self.explorer,
                self.explorer_worker,
                topology_text,
            )
        except Exception:
            emit_workflow_progress(
                "node_completed",
                agent_name="information-gathering-main",
                data={"status": "error"},
            )
            raise
        for item in info_result.get("save_to_topology", []):
            self._append_text(topology_file, str(item))
            emit_workflow_progress(
                "file_updated",
                agent_name="information-gathering-main",
                data={
                    "file_path": str(topology_file),
                    "file_kind": "topology",
                },
            )
        for item in info_result.get("save_to_nodes", []):
            if not isinstance(item, dict):
                continue
            node_id = str(item.get("node_id", "")).strip()
            content = str(item.get("content", "")).strip()
            if not node_id or not content:
                continue
            node_file = (self.input_dir / f"{node_id}.md").resolve()
            if not node_file.exists():
                # worker 发现新节点时自动补建节点文件，并通知前端文件列表新增节点。
                node_seed = "\n".join(
                    [
                        f"# Node: {node_id}",
                        "",
                        f"- node_name: {node_id}",
                    ]
                )
                self._write_text(node_file, node_seed)
                emit_workflow_progress(
                    "topology_node_created",
                    agent_name="information-gathering-main",
                    data={
                        "topology_node_id": node_id,
                        "node_file_path": str(node_file),
                    },
                )
            self._append_text(node_file, content)
            emit_workflow_progress(
                "file_updated",
                agent_name="information-gathering-main",
                data={
                    "file_path": str(node_file),
                    "file_kind": "node",
                },
            )
        self._log_event("information_gathering_completed", result=info_result)
        emit_workflow_progress(
            "node_completed",
            agent_name="information-gathering-main",
            data={"status": "done"},
        )

        topology_text = read_text_file(topology_file)

        # 阶段 2：路径规划 agent 基于最新拓扑写入全局攻击链和节点级验证优先级。
        emit_workflow_progress("node_started", agent_name="path-planner")
        try:
            path_result = await run_path_planning(
                self.path_planner,
                topology_text,
            )
        except Exception:
            emit_workflow_progress(
                "node_completed",
                agent_name="path-planner",
                data={"status": "error"},
            )
            raise
        for item in path_result.get("save_to_topology", []):
            self._append_text(topology_file, str(item))
            emit_workflow_progress(
                "file_updated",
                agent_name="path-planner",
                data={
                    "file_path": str(topology_file),
                    "file_kind": "topology",
                },
            )
        for item in path_result.get("save_to_nodes", []):
            if not isinstance(item, dict):
                continue
            node_id = str(item.get("node_id", "")).strip()
            content = str(item.get("content", "")).strip()
            if not node_id or not content:
                continue
            node_file = (self.input_dir / f"{node_id}.md").resolve()
            if not node_file.exists():
                # 路径规划阶段也允许先登记新节点，再把规划结果写入该节点文件。
                node_seed = "\n".join(
                    [
                        f"# Node: {node_id}",
                        "",
                        f"- node_name: {node_id}",
                    ]
                )
                self._write_text(node_file, node_seed)
                emit_workflow_progress(
                    "topology_node_created",
                    agent_name="path-planner",
                    data={
                        "topology_node_id": node_id,
                        "node_file_path": str(node_file),
                    },
                )
            self._append_text(node_file, content)
            emit_workflow_progress(
                "file_updated",
                agent_name="path-planner",
                data={
                    "file_path": str(node_file),
                    "file_kind": "node",
                },
            )
        self._log_event("path_planning_completed", result=path_result)
        emit_workflow_progress("node_completed", agent_name="path-planner", data={"status": "done"})

        topology_text = read_text_file(topology_file)

        # 阶段 3：漏洞利用主 agent 决策/派发 EX worker，并回收可落盘结论和 flag。
        emit_workflow_progress("node_started", agent_name="exploitation-main")
        try:
            exploitation_result = await run_exploitation_group(
                self.exploiter,
                self.exploiter_worker,
                topology_text,
            )
        except Exception:
            emit_workflow_progress(
                "node_completed",
                agent_name="exploitation-main",
                data={"status": "error"},
            )
            raise
        for item in exploitation_result.get("save_to_topology", []):
            self._append_text(topology_file, str(item))
            emit_workflow_progress(
                "file_updated",
                agent_name="exploitation-main",
                data={
                    "file_path": str(topology_file),
                    "file_kind": "topology",
                },
            )
        for item in exploitation_result.get("save_to_nodes", []):
            if not isinstance(item, dict):
                continue
            node_id = str(item.get("node_id", "")).strip()
            content = str(item.get("content", "")).strip()
            if not node_id or not content:
                continue
            node_file = (self.input_dir / f"{node_id}.md").resolve()
            if not node_file.exists():
                # 利用阶段可能新发现入口或侧向节点，先建文件再写可复核利用结果。
                node_seed = "\n".join(
                    [
                        f"# Node: {node_id}",
                        "",
                        f"- node_name: {node_id}",
                    ]
                )
                self._write_text(node_file, node_seed)
                emit_workflow_progress(
                    "topology_node_created",
                    agent_name="exploitation-main",
                    data={
                        "topology_node_id": node_id,
                        "node_file_path": str(node_file),
                    },
                )
            self._append_text(node_file, content)
            emit_workflow_progress(
                "file_updated",
                agent_name="exploitation-main",
                data={
                    "file_path": str(node_file),
                    "file_kind": "node",
                },
            )
        self._log_event("exploitation_completed", result=exploitation_result)
        emit_workflow_progress("node_completed", agent_name="exploitation-main", data={"status": "done"})

        # 阶段 4：上下文精简 agent 输出“完整文件内容”，这里直接覆盖 topology/node 文件。
        emit_workflow_progress("node_started", agent_name="context-summarizer")
        try:
            summarization_result = await run_context_summarization(
                self.summarizer,
            )
        except Exception:
            emit_workflow_progress(
                "node_completed",
                agent_name="context-summarizer",
                data={"status": "error"},
            )
            raise
        topology_content = str(summarization_result.get("topology_content", "")).strip()
        if topology_content:
            self._write_text(topology_file, topology_content)
            emit_workflow_progress(
                "file_updated",
                agent_name="context-summarizer",
                data={
                    "file_path": str(topology_file),
                    "file_kind": "topology",
                },
            )
        for item in summarization_result.get("node_contents", []):
            if not isinstance(item, dict):
                continue
            node_id = str(item.get("node_id", "")).strip()
            content = str(item.get("content", "")).strip()
            if not node_id or not content:
                continue
            node_file = (self.input_dir / f"{node_id}.md").resolve()
            # node_contents 的语义是“完整文件内容”，不是增量片段，因此使用覆盖写。
            self._write_text(node_file, content)
            emit_workflow_progress(
                "file_updated",
                agent_name="context-summarizer",
                data={
                    "file_path": str(node_file),
                    "file_kind": "node",
                },
            )
        self._log_event("summarization_completed", result=summarization_result)
        emit_workflow_progress("node_completed", agent_name="context-summarizer", data={"status": "done"})

        flag = str(exploitation_result.get("flag", "")).strip()

        # report 一方面给入口层判断是否继续下一轮，一方面保留每个阶段原始结构化输出方便调试。
        report = {
            "success": bool(flag),
            "flag": flag,
            "topology_file": str(topology_file),
            "information_gathering": info_result,
            "path_planning": path_result,
            "exploitation": exploitation_result,
            "summarization": summarization_result,
            "event_count": self.event_count,
        }
        return report

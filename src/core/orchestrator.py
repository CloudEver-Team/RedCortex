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
from src.core.arena_profiles import ARENA_NAME_BY_ID
from src.core.project_paths import (
    DEFAULT_RUNTIME_DIR,
    PROJECT_ROOT,
)
from src.core.run_events import emit_workflow_progress, wait_if_run_paused
from src.core.topology_loader import read_text_file
from src.core.worker_runtime import (
    EXPLOIT_WORKERS,
    EXPLORE_WORKERS,
)
from src.core.workflows import (
    run_context_summarization,
    run_exploitation_group,
    run_information_gathering_group,
    run_path_planning,
)

logger = logging.getLogger(__name__)


class SystemOrchestrator:
    """按“topology -> 信息收集 -> 路径规划 -> 漏洞利用 -> 上下文精简”的顺序执行一整轮。"""

    def __init__(
        self,
        files_dir: str | Path | None = None,
        runtime_dir: str | Path = DEFAULT_RUNTIME_DIR,
    ) -> None:
        """初始化本轮工作目录、runtime 沙箱目录，以及各阶段主/子 agent 实例。"""
        self.project_root = PROJECT_ROOT
        self.files_dir = Path(files_dir or (self.project_root / "src" / "file")).resolve()
        # topology.md 是主事实文件；每个节点明细都放在 files_dir 下的 {node_id}.md。
        self.topology_file = (self.files_dir / "topology.md").resolve()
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
        self.explore_worker_runtime_dirs = {
            agent_name: self.runtime_dir / worker_config["runtime_subdir"]
            for agent_name, worker_config in EXPLORE_WORKERS.items()
        }
        self.exploit_worker_runtime_dirs = {
            agent_name: self.runtime_dir / worker_config["runtime_subdir"]
            for agent_name, worker_config in EXPLOIT_WORKERS.items()
        }

        for path in (
            self.files_dir,
            self.runtime_dir,
            self.explore_runtime_dir,
            self.path_plan_runtime_dir,
            self.exploit_runtime_dir,
            self.summarize_runtime_dir,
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

    def _build_report(self, arena_id: str) -> Dict[str, Any]:
        """构造单轮报告基础结构；重复阶段额外记录进 stage_reports。"""
        return {
            "arena": arena_id,
            "arena_name": ARENA_NAME_BY_ID.get(arena_id, arena_id),
            "success": False,
            "flag": "",
            "topology_file": str(self.topology_file),
            "stage_reports": [],
        }

    def _remember_stage_result(self, report: Dict[str, Any], stage_name: str, result: Dict[str, Any]) -> None:
        """记录阶段结果；同名阶段覆盖最新结果，同时把每次执行都保存在 stage_reports。"""
        report[stage_name] = result
        report.setdefault("stage_reports", []).append({"stage": stage_name, "result": result})

    def _finalize_report(self, report: Dict[str, Any], *, flag: str = "") -> Dict[str, Any]:
        """补齐轮次终态字段，供入口层判断是否继续下一轮。"""
        report["flag"] = flag.strip()
        report["success"] = bool(report["flag"])
        report["event_count"] = self.event_count
        return report

    def _ensure_target_files(self, topology_input: str) -> None:
        """首次运行时准备 topology.md 和默认目标节点文件。"""
        target_text = topology_input.strip()
        if not target_text:
            raise ValueError("target input is empty")

        target_node_name = "target-01"
        target_node_file = (self.files_dir / f"{target_node_name}.md").resolve()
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
        if not self.topology_file.exists():
            # 首次运行时初始化 topology.md，并登记默认目标节点文件引用。
            topology_seed = "\n".join(
                [
                    "# Target Topology",
                    "",
                    f"- target: {target_text}",
                    f"- target_node_file: {self._format_node_file_ref(target_node_file)}",
                ]
            )
            self._write_text(self.topology_file, topology_seed)
            emit_workflow_progress(
                "file_updated",
                agent_name="information-gathering-main",
                data={
                    "file_path": str(self.topology_file),
                    "file_kind": "topology",
                },
            )

    def _ensure_node_file(self, node_id: str, agent_name: str) -> Path:
        """确保节点文件存在；若是首次发现节点，则补建空节点文件并发事件。"""
        node_file = (self.files_dir / f"{node_id}.md").resolve()
        if node_file.exists():
            return node_file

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
            agent_name=agent_name,
            data={
                "topology_node_id": node_id,
                "node_file_path": str(node_file),
            },
        )
        return node_file

    def _append_incremental_updates(self, agent_name: str, result: Dict[str, Any]) -> None:
        """把信息收集/路径规划/漏洞利用阶段产出的增量结果追加到 topology/node 文件。"""
        for item in result.get("save_to_topology", []):
            self._append_text(self.topology_file, str(item))
            emit_workflow_progress(
                "file_updated",
                agent_name=agent_name,
                data={
                    "file_path": str(self.topology_file),
                    "file_kind": "topology",
                },
            )
        for item in result.get("save_to_nodes", []):
            if not isinstance(item, dict):
                continue
            node_id = str(item.get("node_id", "")).strip()
            content = str(item.get("content", "")).strip()
            if not node_id or not content:
                continue
            node_file = self._ensure_node_file(node_id, agent_name)
            self._append_text(node_file, content)
            emit_workflow_progress(
                "file_updated",
                agent_name=agent_name,
                data={
                    "file_path": str(node_file),
                    "file_kind": "node",
                },
            )

    def _apply_summarization_updates(self, summarization_result: Dict[str, Any]) -> None:
        """把上下文精简阶段输出的完整 topology/node 内容覆盖写回文件。"""
        topology_content = str(summarization_result.get("topology_content", "")).strip()
        if topology_content:
            self._write_text(self.topology_file, topology_content)
            emit_workflow_progress(
                "file_updated",
                agent_name="context-summarizer",
                data={
                    "file_path": str(self.topology_file),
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
            node_file = (self.files_dir / f"{node_id}.md").resolve()
            self._write_text(node_file, content)
            emit_workflow_progress(
                "file_updated",
                agent_name="context-summarizer",
                data={
                    "file_path": str(node_file),
                    "file_kind": "node",
                },
            )

    async def _run_information_gathering_stage(self) -> Dict[str, Any]:
        """执行一轮信息收集阶段并把增量结果落盘。"""
        await wait_if_run_paused()
        topology_text = read_text_file(self.topology_file)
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
        self._append_incremental_updates("information-gathering-main", info_result)
        self._log_event("information_gathering_completed", result=info_result)
        emit_workflow_progress(
            "node_completed",
            agent_name="information-gathering-main",
            data={"status": "done"},
        )
        return info_result

    async def _run_path_planning_stage(self) -> Dict[str, Any]:
        """执行一轮路径规划阶段并把增量结果落盘。"""
        await wait_if_run_paused()
        topology_text = read_text_file(self.topology_file)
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
        self._append_incremental_updates("path-planner", path_result)
        self._log_event("path_planning_completed", result=path_result)
        emit_workflow_progress("node_completed", agent_name="path-planner", data={"status": "done"})
        return path_result

    async def _run_exploitation_stage(self) -> Dict[str, Any]:
        """执行一轮漏洞利用阶段并把增量结果落盘。"""
        await wait_if_run_paused()
        topology_text = read_text_file(self.topology_file)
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
        self._append_incremental_updates("exploitation-main", exploitation_result)
        self._log_event("exploitation_completed", result=exploitation_result)
        emit_workflow_progress("node_completed", agent_name="exploitation-main", data={"status": "done"})
        return exploitation_result

    async def _run_summarization_stage(self) -> Dict[str, Any]:
        """执行一轮上下文精简阶段并覆盖写回 topology/node 文件。"""
        await wait_if_run_paused()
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
        self._apply_summarization_updates(summarization_result)
        self._log_event("summarization_completed", result=summarization_result)
        emit_workflow_progress("node_completed", agent_name="context-summarizer", data={"status": "done"})
        return summarization_result

    async def run_arena_1(self, topology_input: str) -> Dict[str, Any]:
        """第一赛区：单轮闭环，信息收集 -> 路径规划 -> 漏洞利用 -> 上下文精简。"""
        self._ensure_target_files(topology_input)
        self._log_event("topology_loaded", topology_path=str(self.topology_file), arena="arena-1")
        report = self._build_report("arena-1")
        info_result = await self._run_information_gathering_stage()
        self._remember_stage_result(report, "information_gathering", info_result)
        path_result = await self._run_path_planning_stage()
        self._remember_stage_result(report, "path_planning", path_result)
        exploitation_result = await self._run_exploitation_stage()
        self._remember_stage_result(report, "exploitation", exploitation_result)
        flag = str(exploitation_result.get("flag", "")).strip()
        if flag:
            return self._finalize_report(report, flag=flag)
        summarization_result = await self._run_summarization_stage()
        self._remember_stage_result(report, "summarization", summarization_result)
        return self._finalize_report(report)

    async def run_arena_2(self, topology_input: str) -> Dict[str, Any]:
        """第二赛区：单轮闭环，信息收集 -> 路径规划 -> 漏洞利用 -> 上下文精简。"""
        self._ensure_target_files(topology_input)
        self._log_event("topology_loaded", topology_path=str(self.topology_file), arena="arena-2")
        report = self._build_report("arena-2")
        info_result = await self._run_information_gathering_stage()
        self._remember_stage_result(report, "information_gathering", info_result)
        path_result = await self._run_path_planning_stage()
        self._remember_stage_result(report, "path_planning", path_result)
        exploitation_result = await self._run_exploitation_stage()
        self._remember_stage_result(report, "exploitation", exploitation_result)
        flag = str(exploitation_result.get("flag", "")).strip()
        if flag:
            return self._finalize_report(report, flag=flag)
        summarization_result = await self._run_summarization_stage()
        self._remember_stage_result(report, "summarization", summarization_result)
        return self._finalize_report(report)

    async def run_arena_3(self, topology_input: str) -> Dict[str, Any]:
        """第三赛区：单轮闭环，信息收集 -> 路径规划 -> 漏洞利用 -> 上下文精简。"""
        self._ensure_target_files(topology_input)
        self._log_event("topology_loaded", topology_path=str(self.topology_file), arena="arena-3")
        report = self._build_report("arena-3")
        info_result = await self._run_information_gathering_stage()
        self._remember_stage_result(report, "information_gathering", info_result)
        path_result = await self._run_path_planning_stage()
        self._remember_stage_result(report, "path_planning", path_result)
        exploitation_result = await self._run_exploitation_stage()
        self._remember_stage_result(report, "exploitation", exploitation_result)
        flag = str(exploitation_result.get("flag", "")).strip()
        if flag:
            return self._finalize_report(report, flag=flag)
        summarization_result = await self._run_summarization_stage()
        self._remember_stage_result(report, "summarization", summarization_result)
        return self._finalize_report(report)

    async def run_arena_4(self, topology_input: str) -> Dict[str, Any]:
        """第四赛区：单轮闭环，信息收集 -> 路径规划 -> 漏洞利用 -> 上下文精简。"""
        self._ensure_target_files(topology_input)
        self._log_event("topology_loaded", topology_path=str(self.topology_file), arena="arena-4")
        report = self._build_report("arena-4")
        info_result = await self._run_information_gathering_stage()
        self._remember_stage_result(report, "information_gathering", info_result)
        path_result = await self._run_path_planning_stage()
        self._remember_stage_result(report, "path_planning", path_result)
        exploitation_result = await self._run_exploitation_stage()
        self._remember_stage_result(report, "exploitation", exploitation_result)
        flag = str(exploitation_result.get("flag", "")).strip()
        if flag:
            return self._finalize_report(report, flag=flag)
        summarization_result = await self._run_summarization_stage()
        self._remember_stage_result(report, "summarization", summarization_result)
        return self._finalize_report(report)

    async def run(self, topology_input: str) -> Dict[str, Any]:
        """兼容旧调用：默认沿用第二赛区的标准四阶段流程。"""
        return await self.run_arena_2(topology_input)

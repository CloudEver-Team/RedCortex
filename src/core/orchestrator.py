"""Main coordinator for the requested multi-agent workflow."""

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
    DEFAULT_GRAPH_DIR,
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
    """Runs topology -> information gathering -> path planning -> exploitation -> summarization."""

    def __init__(
        self,
        input_dir: str | Path = DEFAULT_INPUT_DIR,
        graph_dir: str | Path | None = None,
        runtime_dir: str | Path = DEFAULT_RUNTIME_DIR,
    ) -> None:
        self.project_root = DEFAULT_PROJECT_ROOT
        self.input_dir = Path(input_dir).resolve()
        self.topology_file = (self.input_dir / "topology.md").resolve()
        self.data_dir = self.project_root / "data"
        if graph_dir is None:
            if self.input_dir == DEFAULT_INPUT_DIR.resolve():
                self.graph_dir = DEFAULT_GRAPH_DIR
            else:
                self.graph_dir = (self.input_dir.parent / "graphs").resolve()
        else:
            self.graph_dir = Path(graph_dir).resolve()
        self.logs_dir = self.project_root / "logs"
        self.runtime_dir = Path(runtime_dir).resolve()
        if (
            self.runtime_dir != DEFAULT_RUNTIME_DIR.resolve()
            and not self.runtime_dir.exists()
            and DEFAULT_RUNTIME_DIR.exists()
        ):
            shutil.copytree(DEFAULT_RUNTIME_DIR, self.runtime_dir)
        self.explore_runtime_dir = self.runtime_dir / "claude_code_explore"
        self.path_plan_runtime_dir = self.runtime_dir / "claude_code_path_plan"
        self.exploit_runtime_dir = self.runtime_dir / "claude_code_exploit"
        self.summarize_runtime_dir = self.runtime_dir / "claude_code_summarize"
        self.verify_runtime_dir = self.runtime_dir / "claude_code_verify"
        self.explore_worker_runtime_dirs = {
            "IG-01-asset-recon-discovery": self.runtime_dir / "claude_code_explore1",
            "IG-02-traffic-protocol-analysis": self.runtime_dir / "claude_code_explore2",
            "IG-03-log-forensics-hunting": self.runtime_dir / "claude_code_explore3",
            "IG-04-config-baseline-audit": self.runtime_dir / "claude_code_explore4",
            "IG-05-threat-modeling-intel": self.runtime_dir / "claude_code_explore5",
        }
        self.exploit_worker_runtime_dirs = {
            "EX-01-web-api-exploitation": self.runtime_dir / "claude_code_exploit1",
            "EX-02-authz-session-bypass": self.runtime_dir / "claude_code_exploit2",
            "EX-03-cloud-container-exploitation": self.runtime_dir / "claude_code_exploit3",
            "EX-04-ad-lateral-privesc": self.runtime_dir / "claude_code_exploit4",
            "EX-05-redteam-initialaccess-c2": self.runtime_dir / "claude_code_exploit5",
        }

        for path in (
            self.input_dir,
            self.graph_dir,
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
            path.mkdir(parents=True, exist_ok=True)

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
        self.event_count = 0

    def _log_event(self, event_type: str, **payload: Any) -> None:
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
        path.write_text(text.rstrip() + "\n", encoding="utf-8")

    def _append_text(self, path: Path, text: str) -> None:
        payload = text.strip()
        if not payload:
            return
        if path.exists():
            current = read_text_file(path).rstrip()
            merged = f"{current}\n\n{payload}" if current else payload
        else:
            merged = payload
        self._write_text(path, merged)

    def _format_node_file_ref(self, node_file: Path) -> str:
        try:
            return node_file.relative_to(self.topology_file.parent).as_posix()
        except ValueError:
            return str(node_file)

    async def run(self, topology_input: str) -> Dict[str, Any]:
        target_text = topology_input.strip()
        if not target_text:
            raise ValueError("target input is empty")

        topology_file = self.topology_file
        target_node_name = "target-01"
        target_node_file = (self.input_dir / f"{target_node_name}.md").resolve()
        if not target_node_file.exists():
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

        final_topology_text = read_text_file(topology_file)
        self._write_text(self.graph_dir / "global_network_topology_graph.md", final_topology_text)
        emit_workflow_progress(
            "file_updated",
            agent_name="context-summarizer",
            data={
                "file_path": str(self.graph_dir / "global_network_topology_graph.md"),
                "file_kind": "graph",
            },
        )
        flag = str(exploitation_result.get("flag", "")).strip()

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

"""Main coordinator for the requested multi-agent workflow."""

from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional

from src.agents.common import extract_node_ids
from src.agents.exploiter import ExploiterAgent, ExploiterWorkerAgent
from src.agents.explorer import ExplorerAgent, ExplorerWorkerAgent
from src.agents.path_planner import PathPlannerAgent
from src.agents.summarizer import SummarizerAgent
from src.core.topology_loader import load_topology_bundle, parse_node_markdown, read_text_file
from src.core.workflows import (
    run_context_summarization,
    run_exploitation_group,
    run_information_gathering_group,
    run_path_planning,
)

logger = logging.getLogger(__name__)


class SystemOrchestrator:
    """Runs topology -> information gathering -> path planning -> exploitation -> summarization."""

    def __init__(self, project_root: str = "/opt/tecent_penetration_simple") -> None:
        self.project_root = Path(project_root)
        self.input_dir = self.project_root / "src" / "file"
        self.topology_dir = self.input_dir / "topology"
        self.node_input_dir = self.input_dir / "nodes"
        self.data_dir = self.project_root / "data"
        self.graph_dir = self.data_dir / "graphs"
        self.logs_dir = self.project_root / "logs"

        for path in (
            self.input_dir,
            self.topology_dir,
            self.node_input_dir,
            self.graph_dir,
            self.logs_dir,
            self.project_root / "runtime" / "claude_code_explore",
            self.project_root / "runtime" / "claude_code_exploit",
            self.project_root / "runtime" / "claude_code_summarize",
        ):
            path.mkdir(parents=True, exist_ok=True)

        self.topology_bundle: Optional[Dict[str, Any]] = None
        self.explorer = ExplorerAgent()
        self.explorer_worker = ExplorerWorkerAgent()
        self.path_planner = PathPlannerAgent()
        self.exploiter = ExploiterAgent()
        self.exploiter_worker = ExploiterWorkerAgent()
        self.summarizer = SummarizerAgent()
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

    def _append_markdown_content(self, path: Path, heading: str, content: str) -> None:
        existing = read_text_file(path).rstrip()
        block = f"## {heading}\n{content.strip()}"
        new_text = f"{existing}\n\n{block}\n" if existing else f"{block}\n"
        self._write_text(path, new_text)

    def _build_node_ref(self, node_id: str) -> Dict[str, Any]:
        info_path = self.node_input_dir / f"{node_id}.md"
        source_data = parse_node_markdown(read_text_file(info_path), node_id=node_id)
        metadata = source_data.get("metadata", {})
        if not isinstance(metadata, dict):
            metadata = {}
        return {
            "node_id": node_id,
            "priority": float(metadata.get("priority", 0) or 0),
            "goal": str(metadata.get("goal", source_data.get("goal", ""))).strip(),
            "source_data": source_data,
            "path": str(info_path),
        }

    def _discover_node_ids(self, topology_text: str) -> list[str]:
        ordered_ids: list[str] = []
        seen = set()

        for node_id in extract_node_ids(topology_text):
            if node_id not in seen:
                seen.add(node_id)
                ordered_ids.append(node_id)

        for info_path in sorted(self.node_input_dir.glob("*.md")):
            node_id = info_path.stem
            if node_id not in seen:
                seen.add(node_id)
                ordered_ids.append(node_id)

        return ordered_ids

    def _refresh_node_refs(self) -> list[Dict[str, Any]]:
        if not self.topology_bundle:
            return []

        topology_path = Path(str(self.topology_bundle.get("path", "")))
        topology_text = read_text_file(topology_path)
        refs = [self._build_node_ref(node_id) for node_id in self._discover_node_ids(topology_text)]
        self.topology_bundle["nodes"] = refs
        return refs

    def load_topology_inputs(self, topology_path: str) -> Dict[str, Any]:
        bundle = load_topology_bundle(topology_path)
        self.topology_bundle = bundle
        bundle["nodes"] = self._refresh_node_refs()
        self._log_event("topology_loaded", topology_path=topology_path, nodes=len(bundle.get("nodes", [])))
        return bundle

    def _read_node_files(self) -> Dict[str, str]:
        node_files: Dict[str, str] = {}
        for node_ref in self._refresh_node_refs():
            node_id = str(node_ref.get("node_id", "")).strip()
            if not node_id:
                continue
            path = self.node_input_dir / f"{node_id}.md"
            node_files[node_id] = read_text_file(path)
        return node_files

    def _node_file_paths(self) -> Dict[str, str]:
        file_map: Dict[str, str] = {}
        for node_ref in self._refresh_node_refs():
            node_id = str(node_ref.get("node_id", "")).strip()
            if node_id:
                file_map[node_id] = str(self.node_input_dir / f"{node_id}.md")
        return file_map

    def _apply_save_payload(self, result: Dict[str, Any], *, phase_name: str) -> None:
        if not self.topology_bundle:
            return

        topology_path = Path(str(self.topology_bundle.get("path", "")))
        for content in result.get("save_to_topology", []):
            self._append_markdown_content(topology_path, phase_name, str(content))

        for item in result.get("save_to_nodes", []):
            node_id = str(item.get("node_id", "")).strip()
            content = str(item.get("content", "")).strip()
            if not node_id or not content:
                continue
            node_path = self.node_input_dir / f"{node_id}.md"
            if not node_path.exists():
                self._write_text(node_path, f"# {node_id}\n")
            self._append_markdown_content(node_path, phase_name, content)

        self._refresh_node_refs()

    def _apply_context_summary(self, result: Dict[str, Any]) -> None:
        if not self.topology_bundle:
            return

        topology_path = Path(str(self.topology_bundle.get("path", "")))
        self._write_text(topology_path, str(result.get("topology_content", "")).strip() or read_text_file(topology_path))

        for node_id, content in result.get("node_contents", {}).items():
            node_path = self.node_input_dir / f"{node_id}.md"
            self._write_text(node_path, str(content).strip() or read_text_file(node_path))

        self._refresh_node_refs()

    def _write_run_report(self, report: Dict[str, Any]) -> None:
        lines = [
            "# Workflow Run",
            "",
            f"- generated_at: {datetime.now().isoformat()}",
            f"- event_count: {self.event_count}",
            f"- flag_found: {bool(report.get('flag_found', False))}",
            "",
            "## Information Gathering",
            str(report.get("information_gathering", {}).get("summary", "")).strip() or "(empty)",
            "",
            "## Path Planning",
            str(report.get("path_planning", {}).get("summary", "")).strip() or "(empty)",
            "",
            "## Exploitation",
            str(report.get("exploitation", {}).get("summary", "")).strip() or "(empty)",
            "",
            "## Summarization",
            str(report.get("summarization", {}).get("summary", "")).strip() or "(empty)",
            "",
        ]
        self._write_text(self.data_dir / "workflow_run.md", "\n".join(lines))

    async def run(self, topology_path: str) -> Dict[str, Any]:
        bundle = self.load_topology_inputs(topology_path)
        topology_text = str(bundle.get("text", ""))

        info_result = await run_information_gathering_group(
            self.explorer,
            self.explorer_worker,
            topology_text,
        )
        self._apply_save_payload(info_result, phase_name="信息收集")
        self._log_event("information_gathering_completed", result=info_result)

        topology_text = read_text_file(bundle["path"])
        node_files = self._read_node_files()

        path_result = await run_path_planning(
            self.path_planner,
            topology_text,
            node_files,
        )
        self._apply_save_payload(path_result, phase_name="路径规划")
        self._log_event("path_planning_completed", result=path_result)

        topology_text = read_text_file(bundle["path"])
        node_files = self._read_node_files()

        exploitation_result = await run_exploitation_group(
            self.exploiter,
            self.exploiter_worker,
            topology_text,
            node_files,
            goal="拿到flag",
        )
        self._apply_save_payload(exploitation_result, phase_name="漏洞利用")
        self._log_event("exploitation_completed", result=exploitation_result)

        topology_text = read_text_file(bundle["path"])
        node_files = self._read_node_files()

        summarization_result = await run_context_summarization(
            self.summarizer,
            topology_text,
            node_files,
        )
        self._apply_context_summary(summarization_result)
        self._log_event("summarization_completed", result=summarization_result)

        final_topology_text = read_text_file(bundle["path"])
        self._write_text(self.graph_dir / "global_network_topology_graph.md", final_topology_text)

        report = {
            "success": True,
            "flag_found": bool(exploitation_result.get("flag_found", False)),
            "topology_file": str(bundle.get("path", "")),
            "node_files": sorted(self._node_file_paths().values()),
            "information_gathering": info_result,
            "path_planning": path_result,
            "exploitation": exploitation_result,
            "summarization": summarization_result,
            "event_count": self.event_count,
        }
        self._write_run_report(report)
        return report

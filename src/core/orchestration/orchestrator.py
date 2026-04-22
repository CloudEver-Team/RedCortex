"""Layered workflow orchestrator for the capability-driven multi-agent architecture."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any, Dict

from src.agents.layered import (
    AttackSurfaceMapperAgent,
    ContextCompactorAgent,
    PlannerAgent,
    SpecialistWorkerAgent,
    SupervisorAgent,
    WriteupSubmissionAgent,
    build_writeup_prompt,
)
from src.core.orchestration.result_utils import (
    is_empty_result,
)
from src.core.registry.agents import (
    ATTACK_SURFACE_MAPPER_AGENT,
    CONTEXT_COMPACTOR_AGENT,
    PLANNER_AGENT,
    RECON_AGENT,
    SUPERVISOR_AGENT,
    WORKFLOW_AGENT_SPECS,
    WRITEUP_SUBMISSION_AGENT,
    get_routable_agents_for_names,
)
from src.core.registry.arena_profiles import (
    ARENA_NAME_BY_ID,
    get_arena_allowed_routable_agents,
    get_expected_flag_count,
    get_arena_profile,
    get_arena_prompt,
    get_arena_scheduler_limits,
    should_stop_on_first_flag,
)
from src.core.orchestration.evidence import EvidenceStore
from src.core.orchestration.scheduler import ExecutionScheduler
from src.core.orchestration.memory import MemoryStore
from src.core.orchestration.plan import Plan
from src.core.project_paths import DEFAULT_RUNTIME_DIR, PROJECT_ROOT
from src.core.orchestration.result_utils import summarize_response_diff
from src.core.state.run_events import CURRENT_RUN_ID, emit_workflow_milestone, emit_workflow_progress, set_run_structured_state, wait_if_run_paused
from src.core.runtime.scope import validate_target_scope
from src.core.orchestration.topology import build_analysis_context, read_text_file
from src.core.registry.workflow_profiles import DEFAULT_WORKFLOW_ID, WORKFLOW_NAME_BY_ID
from src.core.orchestration.workflow_io import normalize_save_payload, parse_json_response, run_path_planning

logger = logging.getLogger(__name__)


class SystemOrchestrator:
    """Execute multi-round layered capability-driven multi-agent workflow."""

    DEFAULT_MAX_ROUNDS = 100

    def __init__(
        self,
        files_dir: str | Path | None = None,
        runtime_dir: str | Path = DEFAULT_RUNTIME_DIR,
        workflow_id: str = DEFAULT_WORKFLOW_ID,
        arena_id: str = "",
        expected_flag_count: int | None = None,
        stop_on_first_flag: bool | None = None,
        max_rounds: int | None = None,
        mcp_base_url: str = "",
        agent_node: str = "",
        on_flag_found: Any = None,
    ) -> None:
        self.on_flag_found = on_flag_found
        self.project_root = PROJECT_ROOT
        self._mcp_base_url_override = mcp_base_url.strip() if mcp_base_url else ""
        self.max_rounds = max(1, int(max_rounds or self.DEFAULT_MAX_ROUNDS))
        self.files_dir = Path(files_dir or (self.project_root / "src" / "file")).resolve()
        self.topology_file = (self.files_dir / "topology.md").resolve()
        self.nodes_dir = (self.files_dir / "nodes").resolve()
        self.workspace_dir = self.files_dir.parent
        self.state_dir = (self.workspace_dir / "state").resolve()
        self.artifacts_dir = (self.workspace_dir / "artifacts").resolve()
        self.runtime_dir = Path(runtime_dir).resolve()
        self.workflow_id = workflow_id
        self.workflow_name = WORKFLOW_NAME_BY_ID.get(workflow_id, workflow_id)
        self.arena_id = str(arena_id or "").strip()
        self.arena_name = ARENA_NAME_BY_ID.get(self.arena_id, "")
        self.arena_profile = get_arena_profile(self.arena_id or "")
        self.allowed_routable_agent_names = get_arena_allowed_routable_agents(self.arena_id or "")
        self.allowed_routable_agents = get_routable_agents_for_names(self.allowed_routable_agent_names)
        self.agent_node = str(agent_node or "").strip()
        default_expected_flags = max(1, int(get_expected_flag_count(self.arena_id or "") or 1))
        explicit_expected_flags = None
        if expected_flag_count is not None:
            try:
                explicit_expected_flags = max(1, int(expected_flag_count))
            except (TypeError, ValueError):
                explicit_expected_flags = None
        self.expected_flag_count = explicit_expected_flags or default_expected_flags
        if stop_on_first_flag is None:
            self.stop_on_first_flag = self.expected_flag_count <= 1 if explicit_expected_flags is not None else should_stop_on_first_flag(self.arena_id or "")
        else:
            self.stop_on_first_flag = bool(stop_on_first_flag)
        self.arena_guidance = get_arena_prompt(self.arena_id)
        self.agent_runtime_dirs = {
            spec.name: self.runtime_dir / spec.runtime_subdir
            for spec in WORKFLOW_AGENT_SPECS
        }
        if (
            self.runtime_dir != DEFAULT_RUNTIME_DIR.resolve()
            and not self.runtime_dir.exists()
            and DEFAULT_RUNTIME_DIR.exists()
        ):
            shutil.copytree(DEFAULT_RUNTIME_DIR, self.runtime_dir)
        for path in (
            self.files_dir,
            self.nodes_dir,
            self.state_dir,
            self.artifacts_dir,
            self.runtime_dir,
            *self.agent_runtime_dirs.values(),
        ):
            path.mkdir(parents=True, exist_ok=True)

        self.supervisor = SupervisorAgent(
            cwd=self.agent_runtime_dirs[SUPERVISOR_AGENT.name],
            topology_file=self.topology_file,
            arena_guidance=self.arena_guidance,
            arena_id=self.arena_id,
        )
        self.mapper = AttackSurfaceMapperAgent(
            cwd=self.agent_runtime_dirs[ATTACK_SURFACE_MAPPER_AGENT.name],
            topology_file=self.topology_file,
            arena_guidance=self.arena_guidance,
            arena_id=self.arena_id,
        )
        self.planner = PlannerAgent(
            cwd=self.agent_runtime_dirs[PLANNER_AGENT.name],
            topology_file=self.topology_file,
            arena_guidance=self.arena_guidance,
            arena_id=self.arena_id,
        )
        self.specialist_worker = SpecialistWorkerAgent(
            cwd_by_agent_name=self.agent_runtime_dirs,
            arena_guidance=self.arena_guidance,
            arena_id=self.arena_id,
            mcp_base_url=self._mcp_base_url_override,
        )
        self.writeup_agent = WriteupSubmissionAgent(
            cwd=self.agent_runtime_dirs[WRITEUP_SUBMISSION_AGENT.name],
        )
        self.compactor_agent = ContextCompactorAgent(
            cwd=self.agent_runtime_dirs[CONTEXT_COMPACTOR_AGENT.name],
        )
        self.memory_store = MemoryStore(self.state_dir, topology_file=self.topology_file)
        self.evidence_store = EvidenceStore(self.state_dir, self.artifacts_dir)
        self.scheduler_limits = get_arena_scheduler_limits(self.arena_id or "")
        self.scheduler = ExecutionScheduler(max_concurrency=self.scheduler_limits)
        self.event_count = 0
        self.current_round = 0

    def _log_event(self, event_type: str, **payload: Any) -> None:
        self.event_count += 1
        logger.info(
            "orchestrator_event=%s payload=%s",
            event_type,
            json.dumps({"timestamp": datetime.now().isoformat(), **payload}, ensure_ascii=False, default=str),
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

    def _build_markdown_context(self) -> str:
        return build_analysis_context(self.files_dir, self.topology_file)

    def _build_analysis_context(self) -> str:
        markdown_context = self._build_markdown_context()
        structured_context = self.memory_store.build_prompt_context()
        if structured_context:
            return f"{markdown_context}\n\n{structured_context}".strip()
        return markdown_context

    def _sync_structured_state(self) -> None:
        run_id = CURRENT_RUN_ID.get().strip()
        if not run_id:
            return
        set_run_structured_state(
            run_id,
            evidence=self.evidence_store.load_index(),
            task_graph={},
        )

    def _record_result_payload(self, source_task: str, payload: Any) -> dict[str, Any]:
        if isinstance(payload, dict):
            result_payload = dict(payload)
        else:
            result_payload = {
                "findings": [str(payload).strip()] if str(payload or "").strip() else [],
                "evidence": [],
                "flag": "",
            }
        evidence_ids = self.evidence_store.record_result(result_payload, source_task=source_task)
        if "baseline_response" in result_payload and "candidate_response" in result_payload:
            diff_summary = summarize_response_diff(
                result_payload.get("baseline_response"),
                result_payload.get("candidate_response"),
            )
            diff_evidence_id = self.evidence_store.record(
                kind="response-diff",
                content=diff_summary,
                source_task=source_task,
                summary="baseline vs candidate response diff",
            )
            if diff_evidence_id:
                evidence_ids.append(diff_evidence_id)
        if not evidence_ids and not isinstance(payload, dict):
            evidence_id = self.evidence_store.record(
                kind="worker-output",
                content=str(payload),
                source_task=source_task,
            )
            if evidence_id:
                evidence_ids.append(evidence_id)
        result_payload["evidence_ids"] = evidence_ids
        self._sync_structured_state()
        return result_payload

    def _record_stage_result(self, stage_name: str, result: Dict[str, Any]) -> None:
        for worker_result in result.get("worker_results", []):
            if not isinstance(worker_result, dict):
                continue
            existing_result = worker_result.get("result") if isinstance(worker_result.get("result"), dict) else {}
            if existing_result.get("evidence_ids"):
                continue
            source_task = str(
                worker_result.get("task_id")
                or worker_result.get("description")
                or worker_result.get("agent_name")
                or stage_name
            ).strip()
            self._record_result_payload(
                source_task,
                worker_result.get("result"),
            )
        if result.get("scheduled_results") and isinstance(result.get("scheduled_results"), list):
            for item in result["scheduled_results"]:
                if not isinstance(item, dict):
                    continue
                existing_result = item.get("result") if isinstance(item.get("result"), dict) else {}
                if existing_result.get("evidence_ids"):
                    continue
                source_task = str(item.get("task_id") or stage_name).strip() or stage_name
                self._record_result_payload(
                    source_task,
                    item.get("result"),
                )
        for item in result.get("save_to_topology", []):
            text = str(item or "").strip()
            if not text:
                continue
            self.evidence_store.record(kind="topology-update", content=text, source_task=stage_name)
        for item in result.get("save_to_nodes", []):
            if not isinstance(item, dict):
                continue
            parts: list[str] = []
            for field_name in ("confirmed_assets", "confirmed_vulns", "exploitation_results"):
                values = item.get(field_name) if isinstance(item.get(field_name), list) else []
                for value in values:
                    text = str(value or "").strip()
                    if text:
                        parts.append(f"{field_name}: {text}")
            text = "\n".join(parts).strip()
            if not text:
                continue
            self.evidence_store.record(
                kind="node-update",
                content=text,
                source_task=f"{stage_name}:{item.get('node_id', '')}",
            )
        if str(result.get("flag", "")).strip():
            self._record_result_payload(stage_name, {"flag": str(result.get("flag", "")).strip(), "findings": [], "evidence": []})
        self._sync_structured_state()

    def _render_scheduled_result_markdown(self, task: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
        node_id = str((task.get("inputs") or {}).get("node_id") or "target-01").strip() or "target-01"
        owner = str(task.get("owner") or "").strip()
        confirmed_assets: list[str] = []
        confirmed_vulns: list[str] = []
        exploitation_results: list[str] = []
        for finding in result.get("findings", []) if isinstance(result.get("findings"), list) else []:
            text = str(finding).strip()
            if not text:
                continue
            confirmed_assets.append(f"{text} (agent={owner})")
        flag = str(result.get("flag", "")).strip()
        if flag:
            exploitation_results.append(f"flag: {flag}")
        return {
            "node_id": node_id,
            "confirmed_assets": confirmed_assets,
            "confirmed_vulns": confirmed_vulns,
            "exploitation_results": exploitation_results,
        }

    def _build_report(self, workflow_id: str) -> Dict[str, Any]:
        return {
            "workflow": workflow_id,
            "workflow_name": WORKFLOW_NAME_BY_ID.get(workflow_id, workflow_id),
            "arena": self.arena_id,
            "arena_name": self.arena_name,
            "expected_flags": self.expected_flag_count,
            "stop_on_first_flag": self.stop_on_first_flag,
            "success": False,
            "flag": "",
            "flags": [],
            "topology_file": str(self.topology_file),
            "stage_reports": [],
        }

    def _remember_stage_result(self, report: Dict[str, Any], stage_name: str, result: Dict[str, Any]) -> None:
        report[stage_name] = result
        report.setdefault("stage_reports", []).append({"stage": stage_name, "result": result})

    def _finalize_report(self, report: Dict[str, Any], *, flag: str = "") -> Dict[str, Any]:
        discovered_flags = self.memory_store.load_flags()
        report["flag"] = flag.strip() or (discovered_flags[0] if discovered_flags else "")
        report["flags"] = discovered_flags
        report["flag_count"] = len(discovered_flags)
        report["success"] = (
            bool(discovered_flags)
            if self.stop_on_first_flag
            else len(discovered_flags) >= self.expected_flag_count
        )
        report["completion_reason"] = (
            "stop_on_first_flag"
            if self.stop_on_first_flag and discovered_flags
            else "expected_flag_count_reached"
            if report["success"]
            else "need_more_flags"
        )
        report["event_count"] = self.event_count
        if self.on_flag_found and discovered_flags:
            for f in discovered_flags:
                try:
                    self.on_flag_found(f)
                except Exception:
                    logger.warning("on_flag_found callback error for %s", f, exc_info=True)
        return report

    def _ensure_target_files(self, topology_input: str) -> None:
        target_text = topology_input.strip()
        if not target_text:
            raise ValueError("target input is empty")

        target_node_name = "target-01"
        target_node_file = self._node_file_for_id(target_node_name)
        if not target_node_file.exists():
            node_seed = "\n".join(
                [
                    f"# Node: {target_node_name}",
                    "",
                    "## Confirmed Assets",
                    f"- target: {target_text}",
                    "",
                    "## Confirmed Vulnerabilities",
                    "",
                    "## Exploitation Results",
                ]
            )
            self._write_text(target_node_file, node_seed)
            emit_workflow_progress(
                "topology_node_created",
                agent_name=SUPERVISOR_AGENT.name,
                data={"topology_node_id": target_node_name, "node_file_path": str(target_node_file)},
            )
            emit_workflow_progress(
                "file_updated",
                agent_name=SUPERVISOR_AGENT.name,
                data={"file_path": str(target_node_file), "file_kind": "node"},
            )
        if not self.topology_file.exists():
            topo_lines = [
                "# Network Topology",
                "",
                "## Edges",
            ]
            if self.agent_node:
                topo_lines.append(f"agent-self [{self.agent_node}] — Agent 运行位置（非攻击目标）")
            topo_lines.append(f"# target: {target_text}")
            topology_seed = "\n".join(topo_lines)
            self._write_text(self.topology_file, topology_seed)
            emit_workflow_progress(
                "file_updated",
                agent_name=SUPERVISOR_AGENT.name,
                data={"file_path": str(self.topology_file), "file_kind": "topology"},
            )
        if self.agent_node:
            self._ensure_agent_self_node()
        self._sync_structured_state()

    def _ensure_agent_self_node(self) -> None:
        """Create agent-self node file if agent_node is set."""
        if not self.agent_node:
            return
        node_file = self._node_file_for_id("agent-self")
        if node_file.exists():
            return
        node_seed = "\n".join([
            "# Node: agent-self",
            "",
            "## Confirmed Assets",
            f"- 当前 Agent 运行节点: {self.agent_node}",
            "- 角色: 攻击方操作平台（非攻击目标）",
            "",
            "## Confirmed Vulnerabilities",
            "",
            "## Exploitation Results",
        ])
        self._write_text(node_file, node_seed)
        emit_workflow_progress(
            "topology_node_created",
            agent_name=SUPERVISOR_AGENT.name,
            data={"topology_node_id": "agent-self", "node_file_path": str(node_file)},
        )

    @staticmethod
    def _normalize_node_id(node_id: str) -> str:
        """Keep node ids filesystem-safe while preserving readable asset names."""
        text = str(node_id or "").strip()
        text = re.sub(r"[^A-Za-z0-9._-]+", "-", text).strip(".-")
        return text or "target-01"

    def _node_file_for_id(self, node_id: str) -> Path:
        return (self.nodes_dir / f"{self._normalize_node_id(node_id)}.md").resolve()

    def _ensure_node_file(self, node_id: str, agent_name: str) -> Path:
        node_file = self._node_file_for_id(node_id)
        if node_file.exists():
            return node_file
        node_file.parent.mkdir(parents=True, exist_ok=True)
        node_seed = "\n".join([
            f"# Node: {node_id}",
            "",
            "## Confirmed Assets",
            "",
            "## Confirmed Vulnerabilities",
            "",
            "## Exploitation Results",
        ])
        self._write_text(node_file, node_seed)
        emit_workflow_progress(
            "topology_node_created",
            agent_name=agent_name,
            data={"topology_node_id": node_id, "node_file_path": str(node_file)},
        )
        return node_file

    def _append_incremental_updates(self, agent_name: str, result: Dict[str, Any]) -> None:
        # Topology: only edges/relationships
        for item in result.get("save_to_topology", []):
            edge_text = str(item).strip()
            if edge_text:
                self._append_text(self.topology_file, edge_text)
                emit_workflow_progress(
                    "file_updated",
                    agent_name=agent_name,
                    data={"file_path": str(self.topology_file), "file_kind": "topology"},
                )
        # Nodes: structured three-section format
        for item in result.get("save_to_nodes", []):
            if not isinstance(item, dict):
                continue
            node_id = str(item.get("node_id", "")).strip()
            if not node_id:
                continue
            node_file = self._ensure_node_file(node_id, agent_name)
            sections: list[str] = []
            for asset in (item.get("confirmed_assets") or []):
                s = str(asset).strip()
                if s:
                    sections.append(f"- [asset] {s}")
            for vuln in (item.get("confirmed_vulns") or []):
                s = str(vuln).strip()
                if s:
                    sections.append(f"- [vuln] {s}")
            for exploit in (item.get("exploitation_results") or []):
                s = str(exploit).strip()
                if s:
                    sections.append(f"- [exploit] {s}")
            if sections:
                self._append_text(node_file, "\n".join(sections))
                emit_workflow_progress(
                    "file_updated",
                    agent_name=agent_name,
                    data={"file_path": str(node_file), "file_kind": "node"},
                )

    # ── Checkpoint helpers ──

    def _save_checkpoint(self, round_num: int, stage: str, result: Dict[str, Any] | None = None) -> None:
        checkpoint_dir = self.state_dir / "checkpoints"
        checkpoint_dir.mkdir(parents=True, exist_ok=True)
        if result is not None:
            stage_file = checkpoint_dir / f"round_{round_num}_{stage}.json"
            try:
                stage_file.write_text(json.dumps(result, ensure_ascii=False, default=str), encoding="utf-8")
            except Exception:
                logger.warning("failed to save checkpoint for round=%d stage=%s", round_num, stage)
        progress = {
            "round": round_num,
            "stage": stage,
            "timestamp": datetime.now().isoformat(),
        }
        try:
            (checkpoint_dir / "progress.json").write_text(json.dumps(progress, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass

    def _load_checkpoint_result(self, round_num: int, stage: str) -> Dict[str, Any] | None:
        stage_file = self.state_dir / "checkpoints" / f"round_{round_num}_{stage}.json"
        if not stage_file.exists():
            return None
        try:
            data = json.loads(stage_file.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except Exception:
            return None

    def _load_progress(self) -> Dict[str, Any] | None:
        progress_file = self.state_dir / "checkpoints" / "progress.json"
        if not progress_file.exists():
            return None
        try:
            data = json.loads(progress_file.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except Exception:
            return None

    async def _run_supervisor_stage(self) -> Dict[str, Any]:
        await wait_if_run_paused()
        emit_workflow_milestone("supervisor", "started", summary="判断下一轮从哪个阶段开始")
        sections = [
            "[当前全局渗透上下文]",
            self._build_analysis_context(),
        ]
        if self.current_round >= 2:
            pass
        prompt = "\n\n".join(section for section in sections if section)
        emit_workflow_progress("node_started", agent_name=SUPERVISOR_AGENT.name)

        while True:
            try:
                response = parse_json_response(await self.supervisor.run(prompt))
            except Exception:
                emit_workflow_progress("node_completed", agent_name=SUPERVISOR_AGENT.name, data={"status": "error"})
                logger.warning("Supervisor stage LLM call failed, retrying in 2s...", exc_info=True)
                await asyncio.sleep(2)
                emit_workflow_progress("node_started", agent_name=SUPERVISOR_AGENT.name)
                continue
            if not response:
                logger.warning("Supervisor stage returned empty response, retrying in 2s...")
                await asyncio.sleep(2)
                continue
            break
        emit_workflow_progress("node_completed", agent_name=SUPERVISOR_AGENT.name, data={"status": "done"})
        start_from = str(response.get("start_from") or "recon").strip().lower()
        valid_stages = ("recon", "mapper", "planner")
        if start_from not in valid_stages:
            start_from = "recon"
        reason = str(response.get("task") or response.get("reason") or "").strip()
        result = {
            "start_from": start_from,
            "task": reason,
            "reason": reason,
            "mission_summary": reason,
        }
        self._log_event("supervisor_completed", result=result)
        emit_workflow_milestone("supervisor", "completed",
            summary=f"从 {start_from} 开始: {reason[:80]}" if reason else f"从 {start_from} 开始")
        return result

    async def _run_recon_stage(self, supervisor_result: Dict[str, Any]) -> Dict[str, Any]:
        await wait_if_run_paused()
        emit_workflow_milestone("recon", "started", summary="执行侦察，收集目标信息")
        supervisor_task = str(supervisor_result.get("task") or "").strip()
        task_description = supervisor_task or (
            "目标对象: target-01\n"
            "执行动作: 搜集目标所有可访问的 URL、功能点 API、产品场景和技术栈。\n"
            "成功证据: 明确的 URL 列表、API 接口、端口服务和产品类型。"
        )

        while True:
            try:
                raw_result = await self.specialist_worker.run_named_task(
                    task_description,
                    agent_name=RECON_AGENT.name,
                    context=self._build_analysis_context(),
                    branch_id="recon",
                    execution_scope="recon-stage",
                )
                parsed_result = parse_json_response(raw_result) or {}
            except Exception:
                logger.warning("Recon stage LLM call failed, retrying in 2s...", exc_info=True)
                await asyncio.sleep(2)
                continue
            if not parsed_result:
                logger.warning("Recon stage returned empty result, retrying in 2s...")
                await asyncio.sleep(2)
                continue
            break
        # Recon now outputs save_to_topology/save_to_nodes directly
        normalized = normalize_save_payload(parsed_result)
        flag = str(parsed_result.get("flag", "")).strip()
        result = {
            "save_to_topology": normalized.get("save_to_topology", []),
            "save_to_nodes": normalized.get("save_to_nodes", []),
            "flag": flag,
            "worker_results": [
                {
                    "agent_name": RECON_AGENT.name,
                    "description": task_description,
                    "result": parsed_result,
                }
            ],
        }
        self._append_incremental_updates(RECON_AGENT.name, result)
        self._record_stage_result("recon", result)
        self._log_event("recon_completed", result=result)
        node_count = len(normalized.get("save_to_nodes", []))
        emit_workflow_milestone("recon", "completed",
            summary=self._summarize_stage_result(result) or "侦察完成",
            metrics={"node_count": node_count, "has_flag": bool(flag)})
        return result

    @staticmethod
    def _summarize_stage_result(result: Dict[str, Any], *, max_findings: int = 6) -> str:
        """Produce a compact text summary of a stage result for downstream agents."""
        lines: list[str] = []
        for key in ("mission_summary", "graph_summary", "planning_brief"):
            text = str(result.get(key) or "").strip()
            if text:
                lines.append(text)
        for key in ("focus_order", "constraints", "entry_points"):
            items = result.get(key) if isinstance(result.get(key), list) else []
            for item in items[:4]:
                text = str(item or "").strip()
                if text:
                    lines.append(f"- {text}")
        findings = result.get("findings") if isinstance(result.get("findings"), list) else []
        for item in findings[:max_findings]:
            text = str(item or "").strip()
            if text:
                lines.append(f"- finding: {text}")
        flag = str(result.get("flag") or "").strip()
        if flag:
            lines.append(f"- flag: {flag}")
        return "\n".join(lines).strip()

    async def _run_mapper_stage(self, supervisor_result: Dict[str, Any], recon_result: Dict[str, Any]) -> Dict[str, Any]:
        await wait_if_run_paused()
        emit_workflow_milestone("mapper", "started", summary="分析攻击面，梳理入口点")
        supervisor_summary = self._summarize_stage_result(supervisor_result)
        recon_summary = self._summarize_stage_result(recon_result)
        prompt = "\n\n".join(
            section
            for section in (
                "[当前全局渗透上下文]",
                self._build_analysis_context(),
                "[Supervisor 摘要]",
                supervisor_summary,
                "[Recon 结果摘要]",
                recon_summary,
            )
            if section
        )
        emit_workflow_progress("node_started", agent_name=ATTACK_SURFACE_MAPPER_AGENT.name)

        while True:
            try:
                response = parse_json_response(await self.mapper.run(prompt))
            except Exception:
                emit_workflow_progress("node_completed", agent_name=ATTACK_SURFACE_MAPPER_AGENT.name, data={"status": "error"})
                logger.warning("Mapper stage LLM call failed, retrying in 2s...", exc_info=True)
                await asyncio.sleep(2)
                emit_workflow_progress("node_started", agent_name=ATTACK_SURFACE_MAPPER_AGENT.name)
                continue
            if not response:
                logger.warning("Mapper stage returned empty response, retrying in 2s...")
                await asyncio.sleep(2)
                continue
            break
        emit_workflow_progress("node_completed", agent_name=ATTACK_SURFACE_MAPPER_AGENT.name, data={"status": "done"})
        normalized = normalize_save_payload(response)
        result = {
            "graph_summary": str(response.get("graph_summary") or "").strip(),
            "entry_points": response.get("entry_points") if isinstance(response.get("entry_points"), list) else [],
            "flag_directions": response.get("flag_directions") if isinstance(response.get("flag_directions"), list) else [],
            "save_to_topology": normalized.get("save_to_topology", []),
            "save_to_nodes": normalized.get("save_to_nodes", []),
        }
        self._append_incremental_updates(ATTACK_SURFACE_MAPPER_AGENT.name, result)
        self._record_stage_result("attack_surface_mapping", result)
        self._log_event("attack_surface_mapping_completed", result=result)
        entry_points = result.get("entry_points", [])
        emit_workflow_milestone("mapper", "completed",
            summary=str(result.get("graph_summary") or "").strip() or "攻击面分析完成",
            metrics={"entry_points_count": len(entry_points)})
        return result

    async def _run_planner_stage(self, supervisor_result: Dict[str, Any], mapper_result: Dict[str, Any]) -> Dict[str, Any]:
        await wait_if_run_paused()
        emit_workflow_milestone("planner", "started", summary="制定渗透计划和任务分配")
        # 构建 flag 方向文本供 planner 参考
        flag_dirs = mapper_result.get("flag_directions", [])
        flag_dirs_text = ""
        if flag_dirs:
            lines = ["[Flag可能方向]"]
            for fd in flag_dirs:
                if isinstance(fd, dict):
                    lines.append(
                        f"- 方向: {fd.get('direction', '未知')} | 把握: {fd.get('confidence', '?')} "
                        f"| 依据: {fd.get('basis', '')} | 下一步: {fd.get('next_step', '')}"
                    )
                else:
                    lines.append(f"- {fd}")
            flag_dirs_text = "\n".join(lines)

        planning_context = "\n\n".join(
            section
            for section in (
                supervisor_result.get("task") or supervisor_result.get("reason", ""),
                mapper_result.get("graph_summary", ""),
                "\n".join(f"- entry_point: {item}" for item in mapper_result.get("entry_points", []) if str(item).strip()),
                flag_dirs_text,
            )
            if str(section or "").strip()
        )
        emit_workflow_progress("node_started", agent_name=PLANNER_AGENT.name)

        while True:
            try:
                path_result = await run_path_planning(
                    self.planner,
                    self._build_analysis_context(),
                    planning_context,
                    allowed_owner_names=self.allowed_routable_agent_names,
                )
            except Exception:
                emit_workflow_progress("node_completed", agent_name=PLANNER_AGENT.name, data={"status": "error"})
                logger.warning("Planner stage failed, retrying in 2s...", exc_info=True)
                await asyncio.sleep(2)
                emit_workflow_progress("node_started", agent_name=PLANNER_AGENT.name)
                continue
            break
        self._append_incremental_updates(PLANNER_AGENT.name, path_result)
        self._record_stage_result("planning", path_result)
        plan_tasks = (path_result.get("plan") or {}).get("tasks") if isinstance(path_result.get("plan"), dict) else []
        self._log_event("planning_completed", result=path_result)
        emit_workflow_progress("node_completed", agent_name=PLANNER_AGENT.name, data={"status": "done"})
        tasks_count = len(plan_tasks) if isinstance(plan_tasks, list) else 0
        emit_workflow_milestone("planner", "completed",
            summary=f"计划就绪，共 {tasks_count} 个任务",
            metrics={"tasks_count": tasks_count})
        return path_result

    async def _execute_planned_task(self, task: Any) -> Dict[str, Any]:
        await wait_if_run_paused()
        task_description = task.description.strip()
        owner = str(task.owner or "").strip()
        if owner not in self.allowed_routable_agents:
            allowed = ", ".join(self.allowed_routable_agent_names)
            raise ValueError(
                f"planner assigned invalid owner {owner!r} for task {task.id!r}; "
                f"owner must be one of: {allowed}"
            )
        task.owner = owner

        while True:
            try:
                raw_result = await self.specialist_worker.run_named_task(
                    task_description,
                    agent_name=owner,
                    context=self._build_analysis_context(),
                    branch_id=task.branch_id,
                    session_key=task.id,
                    persist_session=True,
                    execution_scope=task.id,
                )
                parsed_result = parse_json_response(raw_result) or {}
            except Exception:
                logger.warning("Execution task %s LLM call failed, retrying in 2s...", task.id, exc_info=True)
                await asyncio.sleep(2)
                continue
            if not parsed_result:
                logger.warning("Execution task %s returned empty result, retrying in 2s...", task.id)
                await asyncio.sleep(2)
                continue
            break
        # Execution agents now output save_to_topology/save_to_nodes directly
        normalized = normalize_save_payload(parsed_result)
        flag = str(parsed_result.get("flag", "")).strip()
        # Build a result that includes topology updates for _append_incremental_updates
        exec_result = {
            "save_to_topology": normalized.get("save_to_topology", []),
            "save_to_nodes": normalized.get("save_to_nodes", []),
        }
        self._append_incremental_updates(owner, exec_result)
        # Also keep the parsed result for downstream processing
        normalized_result = self._record_result_payload(task.id, parsed_result)
        normalized_result["assigned_owner"] = owner

        empty_result = is_empty_result(normalized_result)
        task_status = "failed" if normalized_result.get("error") else "done"
        if empty_result and not normalized_result.get("error"):
            task_status = "failed"

        normalized_result["_task_status"] = task_status

        self._sync_structured_state()
        return normalized_result

    async def _run_execution_stage(self, plan_payload: Dict[str, Any] | None = None) -> Dict[str, Any]:
        await wait_if_run_paused()
        plan = Plan.from_dict(plan_payload or {})
        tasks_total = len(plan.tasks) if hasattr(plan, 'tasks') else 0
        emit_workflow_milestone("execution", "started",
            summary=f"开始执行 {tasks_total} 个渗透任务",
            metrics={"tasks_total": tasks_total})

        def _persist_task_graph(graph: dict[str, Any]) -> None:
            self._sync_structured_state()
            emit_workflow_progress("task_graph_updated", agent_name=PLANNER_AGENT.name, data={"task_graph": graph})

        scheduler_result = await self.scheduler.run_plan(
            plan,
            execute_task=self._execute_planned_task,
            on_graph_update=_persist_task_graph,
            stop_on_first_flag=self.stop_on_first_flag,
        )
        execution_result: Dict[str, Any] = {
            "save_to_topology": [],
            "save_to_nodes": [],
            "flag": scheduler_result.flag,
            "flags": list(scheduler_result.flags or []),
            "task_graph": scheduler_result.task_graph,
            "scheduled_results": scheduler_result.results,
        }
        completed_task_ids = [
            item.get("task_id")
            for item in scheduler_result.results
            if isinstance(item, dict) and str(item.get("task_id") or "").strip()
        ]
        if completed_task_ids:
            execution_result["save_to_topology"].append(
                "## Specialist Execution Summary\n"
                f"- completed_tasks: {', '.join(str(item) for item in completed_task_ids)}"
            )
        for item in scheduler_result.results:
            if not isinstance(item, dict):
                continue
            task_data = item.get("task") if isinstance(item.get("task"), dict) else {}
            result_data = item.get("result") if isinstance(item.get("result"), dict) else {}
            execution_result["save_to_nodes"].append(self._render_scheduled_result_markdown(task_data, result_data))
        self._append_incremental_updates(PLANNER_AGENT.name, execution_result)
        self._record_stage_result("specialist_execution", execution_result)
        self._log_event("specialist_execution_completed", result=execution_result)
        flags_found = execution_result.get("flags", [])
        completed_count = len(completed_task_ids) if completed_task_ids else 0
        emit_workflow_milestone("execution", "completed",
            summary=f"执行完毕：{completed_count} 个任务完成，{len(flags_found)} 个 flag",
            metrics={"tasks_completed": completed_count, "flags_count": len(flags_found)})
        return execution_result

    async def _run_compaction_stage(self) -> None:
        """Read current topology + node files, ask compactor agent to simplify, then overwrite."""
        await wait_if_run_paused()
        emit_workflow_milestone("compaction", "started", summary="精简拓扑和节点文件")
        emit_workflow_progress("node_started", agent_name=CONTEXT_COMPACTOR_AGENT.name)

        # Build input: current topology + all node files
        sections: list[str] = []
        topology_content = read_text_file(self.topology_file)
        sections.append("[当前全局拓扑文件内容]")
        sections.append(topology_content or "(空)")

        if self.nodes_dir.is_dir():
            for node_file in sorted(self.nodes_dir.glob("*.md")):
                node_id = node_file.stem
                content = read_text_file(node_file)
                if content:
                    sections.append(f"[节点文件: {node_id}]")
                    sections.append(content)

        prompt = "\n\n".join(sections)


        while True:
            try:
                response_text = await self.compactor_agent.run(prompt)
            except Exception:
                emit_workflow_progress("node_completed", agent_name=CONTEXT_COMPACTOR_AGENT.name, data={"status": "error"})
                logger.warning("Compaction stage LLM call failed, retrying in 2s...", exc_info=True)
                await asyncio.sleep(2)
                emit_workflow_progress("node_started", agent_name=CONTEXT_COMPACTOR_AGENT.name)
                continue

            parsed = parse_json_response(response_text)
            if not isinstance(parsed, dict) or not parsed:
                logger.warning("Compactor returned empty/non-dict response, retrying in 2s...")
                await asyncio.sleep(2)
                continue
            break

        emit_workflow_progress("node_completed", agent_name=CONTEXT_COMPACTOR_AGENT.name, data={"status": "done"})

        normalized = normalize_save_payload(parsed)
        save_to_topology = normalized.get("save_to_topology", [])
        save_to_nodes = normalized.get("save_to_nodes", [])

        # Overwrite topology file (not append)
        if save_to_topology:
            self.topology_file.write_text("\n".join(save_to_topology) + "\n", encoding="utf-8")
            emit_workflow_progress("file_updated", agent_name=CONTEXT_COMPACTOR_AGENT.name,
                                   data={"file_path": str(self.topology_file), "file_kind": "topology"})

        # Overwrite node files (not append)
        for node_data in save_to_nodes:
            if not isinstance(node_data, dict):
                continue
            node_id = str(node_data.get("node_id", "")).strip()
            if not node_id:
                continue
            node_file = self._ensure_node_file(node_id, CONTEXT_COMPACTOR_AGENT.name)
            sections_out: list[str] = []
            for asset in (node_data.get("confirmed_assets") or []):
                s = str(asset).strip()
                if s:
                    sections_out.append(f"- [asset] {s}")
            for vuln in (node_data.get("confirmed_vulns") or []):
                s = str(vuln).strip()
                if s:
                    sections_out.append(f"- [vuln] {s}")
            for exploit in (node_data.get("exploitation_results") or []):
                s = str(exploit).strip()
                if s:
                    sections_out.append(f"- [exploit] {s}")
            if sections_out:
                node_file.write_text("\n".join(sections_out) + "\n", encoding="utf-8")
                emit_workflow_progress("file_updated", agent_name=CONTEXT_COMPACTOR_AGENT.name,
                                       data={"file_path": str(node_file), "file_kind": "node"})

        emit_workflow_milestone("compaction", "completed", summary="拓扑和节点文件已精简")

    async def _run_writeup_stage(self, report_payload: Dict[str, Any]) -> Dict[str, Any]:
        await wait_if_run_paused()
        emit_workflow_milestone("writeup", "started", summary="生成渗透测试报告")
        emit_workflow_progress("node_started", agent_name=WRITEUP_SUBMISSION_AGENT.name)

        while True:
            try:
                response_text = await self.writeup_agent.run(
                    build_writeup_prompt(
                        analysis_context=self._build_analysis_context(),
                        report_payload=report_payload,
                    )
                )
            except Exception:
                emit_workflow_progress("node_completed", agent_name=WRITEUP_SUBMISSION_AGENT.name, data={"status": "error"})
                logger.warning("Writeup stage LLM call failed, retrying in 2s...", exc_info=True)
                await asyncio.sleep(2)
                emit_workflow_progress("node_started", agent_name=WRITEUP_SUBMISSION_AGENT.name)
                continue
            result = parse_json_response(response_text)
            if not isinstance(result, dict) or not result:
                logger.warning("Writeup returned empty/non-dict response, retrying in 2s...")
                await asyncio.sleep(2)
                continue
            break
        emit_workflow_progress("node_completed", agent_name=WRITEUP_SUBMISSION_AGENT.name, data={"status": "done"})
        self._log_event("writeup_completed", result=result)
        emit_workflow_milestone("writeup", "completed",
            summary=str(result.get("summary") or "").strip()[:120] or "报告已生成")
        return result

    async def _run_full_cycle(self, topology_input: str, workflow_id: str) -> Dict[str, Any]:
        self._ensure_target_files(topology_input)
        self._log_event("topology_loaded", topology_path=str(self.topology_file), workflow=workflow_id)
        report = self._build_report(workflow_id)

        # ── 开始前先精简已有上下文 ──
        has_existing_context = (
            self.topology_file.exists()
            and self.nodes_dir.is_dir()
            and any(self.nodes_dir.glob("*.md"))
        )
        if has_existing_context:
            logger.info("题目开始前执行一次上下文精简...")
            await self._run_compaction_stage()

        # Check for a prior checkpoint to resume from
        progress = self._load_progress()
        start_round = 1
        resume_stage: str | None = None
        if progress and isinstance(progress.get("round"), int):
            completed_round = int(progress["round"])
            completed_stage = str(progress.get("stage") or "").strip()
            if completed_stage == "execution":
                # Entire round finished; start next round fresh
                start_round = completed_round + 1
            elif completed_stage in ("supervisor", "recon", "mapper", "planner"):
                start_round = completed_round
                resume_stage = completed_stage
            self._log_event("checkpoint_resume", round=start_round, resume_after_stage=resume_stage)

        supervisor_result: Dict[str, Any] = {}
        recon_result: Dict[str, Any] = {}
        mapper_result: Dict[str, Any] = {}
        planning_result: Dict[str, Any] = {}
        execution_result: Dict[str, Any] = {}
        last_round = 0

        stage_order = ["supervisor", "recon", "mapper", "planner", "execution"]

        for round_num in range(start_round, self.max_rounds + 1):
            last_round = round_num
            self.current_round = round_num
            emit_workflow_progress("round_started", data={"round": round_num, "max_rounds": self.max_rounds})
            self._log_event("round_started", round=round_num, max_rounds=self.max_rounds)

            # Determine which stages to skip when resuming mid-round
            skip_until: int = 0
            if resume_stage and round_num == start_round:
                skip_until = stage_order.index(resume_stage) + 1
                resume_stage = None  # only skip on the first resumed round

            # ── Stage 1: Supervisor (stage router) ──
            if skip_until <= 0:
                supervisor_result = await self._run_supervisor_stage()
                self._remember_stage_result(report, "supervisor", supervisor_result)
                self._save_checkpoint(round_num, "supervisor", supervisor_result)
            else:
                supervisor_result = self._load_checkpoint_result(round_num, "supervisor") or supervisor_result

            # Determine start_from: on round 1, always start from recon
            start_from = str(supervisor_result.get("start_from") or "recon").strip().lower()
            if round_num == 1:
                start_from = "recon"
            stage_skip_map = {"recon": 0, "mapper": 1, "planner": 2}
            stage_skip = stage_skip_map.get(start_from, 0)
            if stage_skip > 0:
                self._log_event("supervisor_skip", round=round_num, start_from=start_from,
                                reason=str(supervisor_result.get("reason") or ""))

            # ── Stage 2: Recon ──
            if skip_until <= 1 and stage_skip <= 0:
                recon_result = await self._run_recon_stage(supervisor_result)
                self._remember_stage_result(report, "recon", recon_result)
                self._save_checkpoint(round_num, "recon", recon_result)
            else:
                recon_result = self._load_checkpoint_result(round_num, "recon") or recon_result

            # ── Stage 3: Mapper ──
            if skip_until <= 2 and stage_skip <= 1:
                mapper_result = await self._run_mapper_stage(supervisor_result, recon_result)
                self._remember_stage_result(report, "attack_surface_mapping", mapper_result)
                self._save_checkpoint(round_num, "mapper", mapper_result)
            else:
                mapper_result = self._load_checkpoint_result(round_num, "mapper") or mapper_result

            # ── Stage 4: Planner ──
            if skip_until <= 3 and stage_skip <= 2:
                planning_result = await self._run_planner_stage(supervisor_result, mapper_result)
                self._remember_stage_result(report, "planning", planning_result)
                self._save_checkpoint(round_num, "planner", planning_result)
            else:
                planning_result = self._load_checkpoint_result(round_num, "planner") or planning_result

            # ── Stage 5: Execution ──
            execution_result = await self._run_execution_stage(planning_result.get("plan"))
            self._remember_stage_result(report, "specialist_execution", execution_result)
            self._save_checkpoint(round_num, "execution", execution_result)

            # ── Stage 6: Compaction (simplify topology + nodes for next round) ──
            await self._run_compaction_stage()

            # ── Check stopping conditions ──
            discovered_flags = self.memory_store.load_flags()
            if self.on_flag_found and discovered_flags:
                for f in discovered_flags:
                    try:
                        self.on_flag_found(f)
                    except Exception:
                        logger.warning("on_flag_found callback error for %s", f, exc_info=True)
            if self.stop_on_first_flag and discovered_flags:
                self._log_event("stop_flag_found", round=round_num, flags=discovered_flags)
                break
            if len(discovered_flags) >= self.expected_flag_count:
                self._log_event("stop_enough_flags", round=round_num, flags=discovered_flags)
                break

            self._log_event("round_completed", round=round_num, flags_so_far=len(discovered_flags))

        # ── Final: Writeup ──
        report["total_rounds"] = last_round
        writeup_result = await self._run_writeup_stage(
            {
                "supervisor": supervisor_result,
                "recon": recon_result,
                "attack_surface_mapping": mapper_result,
                "planning": planning_result,
                "specialist_execution": execution_result,
            }
        )
        self._remember_stage_result(report, "writeup", writeup_result)
        self._save_checkpoint(last_round, "writeup", writeup_result)

        flag = str(execution_result.get("flag") or writeup_result.get("flag") or "").strip()
        return self._finalize_report(report, flag=flag)

    async def run_workflow(self, topology_input: str) -> Dict[str, Any]:
        validate_target_scope(topology_input)
        return await self._run_full_cycle(topology_input, self.workflow_id)

    async def run(self, topology_input: str) -> Dict[str, Any]:
        return await self.run_workflow(topology_input)

"""Layered workflow orchestrator for the capability-driven multi-agent architecture."""

from __future__ import annotations

import json
import logging
import os
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any, Dict

from src.agents.layered import (
    AttackSurfaceMapperAgent,
    EvidenceVerificationAgent,
    PlannerAgent,
    SpecialistWorkerAgent,
    SupervisorAgent,
    WriteupSubmissionAgent,
    build_verification_prompt,
    build_writeup_prompt,
)
from src.core.action_guard import (
    detect_repeated_result,
    is_empty_result,
    record_task_attempt,
    reject_task_strategy,
    should_skip_task,
)
from src.core.agent_registry import (
    ATTACK_SURFACE_MAPPER_AGENT,
    EVIDENCE_VERIFICATION_AGENT,
    PLANNER_AGENT,
    RECON_AGENT,
    SUPERVISOR_AGENT,
    WORKFLOW_AGENT_SPECS,
    WRITEUP_SUBMISSION_AGENT,
    get_routable_agents_for_names,
    infer_owner_from_text,
)
from src.core.arena_profiles import (
    ARENA_NAME_BY_ID,
    get_arena_allowed_routable_agents,
    get_expected_flag_count,
    get_arena_profile,
    get_arena_prompt,
    get_arena_scheduler_limits,
    should_stop_on_first_flag,
)
from src.core.config import MCP_BASE_URL
from src.core.evidence_store import EvidenceStore
from src.core.execution_scheduler import ExecutionScheduler
from src.core.memory_store import MemoryStore
from src.core.plan_ir import Plan
from src.core.project_paths import DEFAULT_RUNTIME_DIR, PROJECT_ROOT
from src.core.response_diff import summarize_response_diff
from src.core.run_events import CURRENT_RUN_ID, emit_workflow_milestone, emit_workflow_progress, set_run_structured_state, wait_if_run_paused
from src.core.scene_builder import build_scene_catalog, summarize_scene_catalog
from src.core.strategy_registry import render_strategy_instructions
from src.core.topology_loader import build_analysis_context, read_text_file
from src.core.verifier import verify_result
from src.core.workflow_profiles import DEFAULT_WORKFLOW_ID, WORKFLOW_NAME_BY_ID
from src.core.workflows import normalize_save_payload, parse_json_response, run_path_planning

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
    ) -> None:
        self.project_root = PROJECT_ROOT
        self._mcp_base_url_override = mcp_base_url.strip() if mcp_base_url else ""
        self.max_rounds = max(1, int(max_rounds or self.DEFAULT_MAX_ROUNDS))
        self.files_dir = Path(files_dir or (self.project_root / "src" / "file")).resolve()
        self.topology_file = (self.files_dir / "topology.md").resolve()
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
        self._sync_runtime_mcp_configs()

        for path in (
            self.files_dir,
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
        )
        self.evidence_verifier = EvidenceVerificationAgent(
            cwd=self.agent_runtime_dirs[EVIDENCE_VERIFICATION_AGENT.name],
        )
        self.writeup_agent = WriteupSubmissionAgent(
            cwd=self.agent_runtime_dirs[WRITEUP_SUBMISSION_AGENT.name],
        )
        self.memory_store = MemoryStore(self.state_dir, topology_file=self.topology_file)
        self.evidence_store = EvidenceStore(self.state_dir, self.artifacts_dir)
        self.scheduler_limits = get_arena_scheduler_limits(self.arena_id or "")
        self.scheduler = ExecutionScheduler(max_concurrency=self.scheduler_limits)
        self.event_count = 0
        self.current_round = 0

    def _sync_runtime_mcp_configs(self) -> None:
        """Rewrite copied runtime templates so they point to the current in-process MCP server."""
        mcp_base_url = (
            self._mcp_base_url_override
            or os.getenv("MCP_BASE_URL", MCP_BASE_URL).strip()
            or MCP_BASE_URL
        )
        for config_path in self.runtime_dir.rglob(".mcp.json"):
            try:
                payload = json.loads(config_path.read_text(encoding="utf-8"))
            except Exception:
                logger.warning("failed to parse mcp config: %s", config_path)
                continue
            servers = payload.get("mcpServers")
            if not isinstance(servers, dict):
                continue
            sandbox_server = servers.get("sandbox")
            if not isinstance(sandbox_server, dict):
                continue
            sandbox_server["type"] = "http"
            sandbox_server["url"] = mcp_base_url
            config_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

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
        structured_context = self.memory_store.build_prompt_context(arena_id=self.arena_id)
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
            task_graph=self.memory_store.load_task_graph(),
        )

    def _refresh_scene_catalog(self) -> list[dict[str, Any]]:
        self._sync_structured_state()
        return []

    def _merge_verification(self, fallback: dict[str, Any], agent_payload: dict[str, Any] | None) -> dict[str, Any]:
        if not isinstance(agent_payload, dict) or not agent_payload:
            return fallback
        status = str(agent_payload.get("status") or "").strip().lower()
        confidence = agent_payload.get("confidence")
        try:
            confidence_value = max(0.0, min(1.0, float(confidence)))
        except (TypeError, ValueError):
            confidence_value = float(fallback.get("confidence") or 0.0)
        flag = str(agent_payload.get("flag") or fallback.get("flag") or "").strip()
        if status == "confirmed":
            confirmed = True
        elif status in {"suspicious", "rejected"}:
            confirmed = False
        else:
            confirmed = bool(fallback.get("confirmed"))
        merged = dict(fallback)
        merged.update(
            {
                "confirmed": confirmed,
                "confidence": confidence_value,
                "status": status or ("confirmed" if confirmed else "unverified"),
                "flag": flag,
                "judgement": str(agent_payload.get("judgement") or "").strip(),
                "verified_findings": agent_payload.get("verified_findings") if isinstance(agent_payload.get("verified_findings"), list) else [],
                "missing_evidence": agent_payload.get("missing_evidence") if isinstance(agent_payload.get("missing_evidence"), list) else [],
            }
        )
        return merged

    def _record_result_payload(self, source_task: str, payload: Any, *, verification_override: dict[str, Any] | None = None) -> dict[str, Any]:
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
        # Extract flags from result into flags.jsonl
        for flag_val in (result_payload.get("flags", []) if isinstance(result_payload.get("flags"), list) else []):
            flag_str = str(flag_val or "").strip()
            if flag_str:
                self.memory_store.append_flag(flag_str, source=source_task)
        single_flag = str(result_payload.get("flag", "")).strip()
        if single_flag:
            self.memory_store.append_flag(single_flag, source=source_task)
        fallback_verification = verify_result(result_payload, evidence_ids=evidence_ids)
        result_payload["evidence_ids"] = evidence_ids
        result_payload["verification"] = self._merge_verification(fallback_verification, verification_override)
        self._sync_structured_state()
        return result_payload

    async def _judge_result(self, source_task: str, result_payload: dict[str, Any]) -> dict[str, Any]:
        await wait_if_run_paused()
        emit_workflow_progress("node_started", agent_name=EVIDENCE_VERIFICATION_AGENT.name)
        try:
            response_text = await self.evidence_verifier.run(
                build_verification_prompt(
                    analysis_context=self._build_analysis_context(),
                    source_task=source_task,
                    result_payload=result_payload,
                )
            )
        except Exception:
            emit_workflow_progress("node_completed", agent_name=EVIDENCE_VERIFICATION_AGENT.name, data={"status": "error"})
            raise
        emit_workflow_progress("node_completed", agent_name=EVIDENCE_VERIFICATION_AGENT.name, data={"status": "done"})
        parsed = parse_json_response(response_text)
        return parsed if isinstance(parsed, dict) else {}

    def _record_stage_result(self, stage_name: str, result: Dict[str, Any]) -> None:
        if result.get("plan") and isinstance(result.get("plan"), dict):
            self.memory_store.save_plan(result["plan"])
        if result.get("task_graph") and isinstance(result.get("task_graph"), dict):
            self.memory_store.save_task_graph(result["task_graph"])
        for worker_result in result.get("worker_results", []):
            if not isinstance(worker_result, dict):
                continue
            existing_result = worker_result.get("result") if isinstance(worker_result.get("result"), dict) else {}
            if existing_result.get("evidence_ids"):
                continue
            source_task = str(
                worker_result.get("task_id")
                or worker_result.get("task_description")
                or worker_result.get("agent_name")
                or stage_name
            ).strip()
            self._record_result_payload(
                source_task,
                worker_result.get("result"),
                verification_override=worker_result.get("verification") if isinstance(worker_result.get("verification"), dict) else None,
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
                    verification_override=(item.get("result") or {}).get("verification") if isinstance(item.get("result"), dict) else None,
                )
        for item in result.get("save_to_topology", []):
            text = str(item or "").strip()
            if not text:
                continue
            self.evidence_store.record(kind="topology-update", content=text, source_task=stage_name)
        for item in result.get("save_to_nodes", []):
            if not isinstance(item, dict):
                continue
            text = str(item.get("content") or "").strip()
            if not text:
                continue
            self.evidence_store.record(
                kind="node-update",
                content=text,
                source_task=f"{stage_name}:{item.get('node_id', '')}",
            )
        if str(result.get("flag", "")).strip():
            self._record_result_payload(stage_name, {"flag": str(result.get("flag", "")).strip(), "findings": [], "evidence": []})
        self._refresh_scene_catalog()
        self._sync_structured_state()

    def _render_result_projection(self, *, title: str, agent_name: str, task_description: str, result_payload: dict[str, Any], node_id: str = "target-01") -> dict[str, Any]:
        # Topology: no content from result projection (edges only come from agent discovery)
        topology_updates: list[str] = []
        # Node: classify findings into three-section format
        confirmed_assets: list[str] = []
        confirmed_vulns: list[str] = []
        exploitation_results: list[str] = []
        verification = result_payload.get("verification") if isinstance(result_payload.get("verification"), dict) else {}
        is_confirmed = verification.get("confirmed") or (verification.get("status") or "").lower() == "confirmed"
        for finding in result_payload.get("findings", []) if isinstance(result_payload.get("findings"), list) else []:
            text = str(finding).strip()
            if not text:
                continue
            if is_confirmed:
                confirmed_assets.append(f"{text} (agent={agent_name})")
            else:
                confirmed_assets.append(f"{text} (unverified, agent={agent_name})")
        flag = str(result_payload.get("flag", "")).strip()
        if flag:
            exploitation_results.append(f"flag: {flag}")
        return {
            "save_to_topology": topology_updates,
            "save_to_nodes": [{
                "node_id": node_id,
                "confirmed_assets": confirmed_assets,
                "confirmed_vulns": confirmed_vulns,
                "exploitation_results": exploitation_results,
            }],
        }

    def _render_scheduled_result_markdown(self, task: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
        node_id = str((task.get("inputs") or {}).get("node_id") or "target-01").strip() or "target-01"
        verification = result.get("verification") if isinstance(result.get("verification"), dict) else {}
        is_confirmed = verification.get("confirmed") or (verification.get("status") or "").lower() == "confirmed"
        owner = str(task.get("owner") or "").strip()
        confirmed_assets: list[str] = []
        confirmed_vulns: list[str] = []
        exploitation_results: list[str] = []
        for finding in result.get("findings", []) if isinstance(result.get("findings"), list) else []:
            text = str(finding).strip()
            if not text:
                continue
            if is_confirmed:
                confirmed_assets.append(f"{text} (agent={owner})")
            else:
                confirmed_assets.append(f"{text} (unverified, agent={owner})")
        flag = str(result.get("flag", "")).strip()
        if flag:
            exploitation_results.append(f"flag: {flag}")
        return {
            "node_id": node_id,
            "confirmed_assets": confirmed_assets,
            "confirmed_vulns": confirmed_vulns,
            "exploitation_results": exploitation_results,
        }

    def _normalize_task_owner_for_arena(self, requested_owner: str, task_description: str, *, stage: str = "exploit") -> str:
        normalized_owner = str(requested_owner or "").strip()
        if normalized_owner in self.allowed_routable_agents:
            return normalized_owner
        fallback_owner = RECON_AGENT.name if str(stage or "").strip().lower() == "recon" else next(
            (
                agent_name
                for agent_name in self.allowed_routable_agent_names
                if agent_name != RECON_AGENT.name
            ),
            RECON_AGENT.name,
        )
        return infer_owner_from_text(
            task_description,
            fallback=fallback_owner,
            allowed_agent_names=self.allowed_routable_agent_names,
        )

    def _sanitize_plan_for_arena(self, plan_payload: dict[str, Any] | None) -> dict[str, Any]:
        if not isinstance(plan_payload, dict):
            return {}
        sanitized = dict(plan_payload)
        tasks_payload = sanitized.get("tasks")
        sanitized_tasks: list[dict[str, Any]] = []
        if isinstance(tasks_payload, list):
            for item in tasks_payload:
                if not isinstance(item, dict):
                    continue
                task_payload = dict(item)
                description = str(task_payload.get("description") or task_payload.get("task_description") or "").strip()
                stage = str(task_payload.get("stage") or "exploit").strip().lower() or "exploit"
                task_payload["owner"] = self._normalize_task_owner_for_arena(
                    str(task_payload.get("owner") or task_payload.get("agent_name") or "").strip(),
                    description,
                    stage=stage,
                )
                sanitized_tasks.append(task_payload)
        sanitized["tasks"] = sanitized_tasks
        sanitized["max_concurrency"] = dict(self.scheduler_limits)
        metadata = sanitized.get("metadata") if isinstance(sanitized.get("metadata"), dict) else {}
        metadata.update(
            {
                "arena_id": self.arena_id,
                "expected_flags": self.expected_flag_count,
                "stop_on_first_flag": self.stop_on_first_flag,
                "allowed_routable_agents": list(self.allowed_routable_agent_names),
            }
        )
        sanitized["metadata"] = metadata
        return sanitized

    def _build_fallback_scheduler_plan(self, supervisor_result: dict[str, Any], mapper_result: dict[str, Any]) -> dict[str, Any]:
        tasks: list[dict[str, Any]] = []
        recon_task_id = "recon-bootstrap"
        recon_description = str(supervisor_result.get("recon_task") or "").strip()
        target_stop_conditions = (
            [{"type": "flag_found"}]
            if self.stop_on_first_flag
            else [{"type": "enough_flags", "value": self.expected_flag_count}]
        )
        if recon_description:
            tasks.append(
                {
                    "id": recon_task_id,
                    "stage": "recon",
                    "owner": RECON_AGENT.name,
                    "description": recon_description,
                    "strategy": "bootstrap_recon",
                    "depends_on": [],
                    "inputs": {"node_id": "target-01"},
                    "expected_evidence": ["target_fingerprint"],
                    "stop_conditions": [{"type": "enough_context"}],
                    "retry_policy": {"max_attempts": 1, "on": "manual"},
                }
            )

        scenes = self._refresh_scene_catalog()
        for index, scene in enumerate(scenes[:2], start=1):
            scene_text = json.dumps(scene, ensure_ascii=False, default=str)
            owner = self._normalize_task_owner_for_arena("", scene_text, stage="exploit")
            scene_id = str(scene.get("scene_id") or f"scene-{index}").strip()
            candidate_vulns = ", ".join(str(item) for item in (scene.get("candidate_vulns") or [])[:3]) or "高价值突破点"
            description = "\n".join(
                [
                    f"目标对象: {', '.join(str(item) for item in (scene.get('apis') or [])[:4]) or 'target-01'}",
                    f"已知信息: 场景 {scene_id} 暴露的高价值线索为 {candidate_vulns}。",
                    f"执行动作: 使用 {owner} 最小闭环验证该场景的可利用路径，并尽量获取敏感结果或 flag。",
                    "边界限制: 不扩展到未在当前上下文出现的新资产。",
                    "成功证据: 可复现响应差异、敏感数据、权限提升、命令执行或真实 flag。",
                ]
            )
            tasks.append(
                {
                    "id": f"{scene_id}-{owner}",
                    "stage": "exploit" if owner != RECON_AGENT.name else "recon",
                    "owner": owner,
                    "description": description,
                    "strategy": "fallback_scene_chain",
                    "depends_on": [recon_task_id] if recon_description else [],
                    "inputs": {"node_id": "target-01"},
                    "expected_evidence": ["validated_path"],
                    "stop_conditions": list(target_stop_conditions),
                    "retry_policy": {"max_attempts": 2, "on": "empty_or_duplicate"},
                }
            )
        if not tasks:
            tasks.append(
                {
                    "id": recon_task_id,
                    "stage": "recon",
                    "owner": RECON_AGENT.name,
                    "description": recon_description or "目标对象: target-01\n执行动作: 做一次最低成本的指纹与入口侦察。\n成功证据: 服务、页面、端口、认证点或高价值入口线索。",
                    "strategy": "bootstrap_recon",
                    "depends_on": [],
                    "inputs": {"node_id": "target-01"},
                    "expected_evidence": ["target_fingerprint"],
                    "stop_conditions": [{"type": "enough_context"}],
                    "retry_policy": {"max_attempts": 1, "on": "manual"},
                }
            )
        return {
            "plan_id": "layered-fallback-plan",
            "goal": str(supervisor_result.get("mission_summary") or "obtain flag").strip() or "obtain flag",
            "tasks": tasks,
            "max_concurrency": dict(self.scheduler_limits),
            "metadata": {
                "planner": PLANNER_AGENT.name,
                "source": "fallback",
                "arena_id": self.arena_id,
                "expected_flags": self.expected_flag_count,
                "stop_on_first_flag": self.stop_on_first_flag,
                "allowed_routable_agents": list(self.allowed_routable_agent_names),
                "entry_points": mapper_result.get("entry_points") if isinstance(mapper_result.get("entry_points"), list) else [],
            },
        }

    def _format_node_file_ref(self, node_file: Path) -> str:
        try:
            return node_file.relative_to(self.topology_file.parent).as_posix()
        except ValueError:
            return str(node_file)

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
        return report

    def _ensure_target_files(self, topology_input: str) -> None:
        target_text = topology_input.strip()
        if not target_text:
            raise ValueError("target input is empty")

        target_node_name = "target-01"
        target_node_file = (self.files_dir / f"{target_node_name}.md").resolve()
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
            topology_seed = "\n".join(
                [
                    "# Network Topology",
                    "",
                    "## Edges",
                    f"# target: {target_text}",
                ]
            )
            self._write_text(self.topology_file, topology_seed)
            emit_workflow_progress(
                "file_updated",
                agent_name=SUPERVISOR_AGENT.name,
                data={"file_path": str(self.topology_file), "file_kind": "topology"},
            )
        self._refresh_scene_catalog()
        self._sync_structured_state()

    def _ensure_node_file(self, node_id: str, agent_name: str) -> Path:
        node_file = (self.files_dir / f"{node_id}.md").resolve()
        if node_file.exists():
            return node_file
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
            # New structured format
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
            # Legacy fallback: raw content
            if not sections:
                content = str(item.get("content", "")).strip()
                if content:
                    sections.append(content)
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

    def _clear_checkpoint(self) -> None:
        checkpoint_dir = self.state_dir / "checkpoints"
        if checkpoint_dir.exists():
            shutil.rmtree(checkpoint_dir, ignore_errors=True)

    # ── Selective verification helpers ──

    @staticmethod
    def _should_verify(result: dict[str, Any]) -> bool:
        """Only invoke the judge agent for results claiming meaningful findings."""
        if str(result.get("flag") or "").strip():
            return True
        findings = result.get("findings") if isinstance(result.get("findings"), list) else []
        if any(str(f or "").strip() for f in findings):
            return True
        evidence = result.get("evidence") if isinstance(result.get("evidence"), list) else []
        if any(str(e or "").strip() for e in evidence):
            return True
        return False

    @staticmethod
    def _quick_verify(result: dict[str, Any]) -> dict[str, Any]:
        """Lightweight heuristic for empty / failed results — skips the judge agent."""
        return {
            "confirmed": False,
            "confidence": 0.1,
            "status": "unverified",
            "flag": "",
            "judgement": "skipped: no meaningful findings to verify",
            "verified_findings": [],
            "missing_evidence": [],
        }

    @staticmethod
    def _supervisor_says_halt(supervisor_result: Dict[str, Any]) -> bool:
        """Check if supervisor explicitly requested a halt."""
        mission = str(supervisor_result.get("mission_summary") or "").lower()
        for keyword in ("halt", "停止", "结束", "no further action", "无需继续"):
            if keyword in mission:
                return True
        stop_conditions = supervisor_result.get("stop_conditions") if isinstance(supervisor_result.get("stop_conditions"), list) else []
        for cond in stop_conditions:
            cond_text = str(cond).lower()
            if any(kw in cond_text for kw in ("halt", "stop_now", "all_flags_captured", "停止")):
                return True
        return False

    async def _run_supervisor_stage(self) -> Dict[str, Any]:
        await wait_if_run_paused()
        emit_workflow_milestone("supervisor", "started", summary="分析目标，制定渗透方向")
        scenes = self._refresh_scene_catalog()
        sections = [
            "[当前全局渗透上下文]",
            self._build_analysis_context(),
            "[当前场景摘要]",
            summarize_scene_catalog(scenes),
        ]
        # Inject structured failure summary for rounds ≥ 2
        if self.current_round >= 2:
            failure_summary = self.memory_store.build_round_failure_summary()
            if failure_summary:
                sections.append(failure_summary)
                sections.append(
                    f"[当前轮次: Round {self.current_round}/{self.max_rounds}] "
                    "请根据上轮失败分析调整策略方向，避免重复已失败的攻击路径。"
                )
        prompt = "\n\n".join(section for section in sections if section)
        emit_workflow_progress("node_started", agent_name=SUPERVISOR_AGENT.name)
        try:
            response = parse_json_response(await self.supervisor.run(prompt))
        except Exception:
            emit_workflow_progress("node_completed", agent_name=SUPERVISOR_AGENT.name, data={"status": "error"})
            emit_workflow_milestone("supervisor", "failed", summary="Supervisor 执行失败")
            raise
        emit_workflow_progress("node_completed", agent_name=SUPERVISOR_AGENT.name, data={"status": "done"})
        normalized = normalize_save_payload(response)
        result = {
            "mission_summary": str(response.get("mission_summary") or "").strip(),
            "focus_order": response.get("focus_order") if isinstance(response.get("focus_order"), list) else [],
            "constraints": response.get("constraints") if isinstance(response.get("constraints"), list) else [],
            "stop_conditions": response.get("stop_conditions") if isinstance(response.get("stop_conditions"), list) else [],
            "recon_task": str(response.get("recon_task") or "").strip(),
            "planning_brief": str(response.get("planning_brief") or "").strip(),
            "save_to_topology": normalized.get("topology_updates", []),
            "save_to_nodes": normalized.get("node_updates", []),
        }
        self._append_incremental_updates(SUPERVISOR_AGENT.name, result)
        self._record_stage_result("supervisor", result)
        self.memory_store.append_decision(
            {
                "stage": "supervisor",
                "status": "done",
                "summary": str(result.get("mission_summary") or "supervisor completed").strip(),
            }
        )
        self._log_event("supervisor_completed", result=result)
        summary = str(result.get("mission_summary") or "").strip()
        focus = result.get("focus_order", [])
        emit_workflow_milestone("supervisor", "completed",
            summary=summary or "Supervisor 完成分析",
            metrics={"focus_count": len(focus)})
        return result

    async def _run_recon_stage(self, supervisor_result: Dict[str, Any]) -> Dict[str, Any]:
        await wait_if_run_paused()
        emit_workflow_milestone("recon", "started", summary="执行侦察，收集目标信息")
        task_description = str(supervisor_result.get("recon_task") or "").strip() or (
            "目标对象: target-01\n执行动作: 对当前目标做一次最低成本的资产、服务、页面和认证点侦察。\n成功证据: 明确的入口点、技术栈、端口、页面或认证线索。"
        )
        raw_result = await self.specialist_worker.run_named_task(
            task_description,
            agent_name=RECON_AGENT.name,
            context=self._build_analysis_context(),
            branch_id="recon",
            execution_scope="recon-stage",
        )
        parsed_result = parse_json_response(raw_result) or {"findings": [raw_result], "evidence": [], "flag": ""}
        judged = (await self._judge_result("recon-stage", parsed_result)) if self._should_verify(parsed_result) else self._quick_verify(parsed_result)
        normalized_result = self._record_result_payload("recon-stage", parsed_result, verification_override=judged)
        projection = self._render_result_projection(
            title="Recon Summary",
            agent_name=RECON_AGENT.name,
            task_description=task_description,
            result_payload=normalized_result,
        )
        result = {
            **projection,
            "worker_results": [
                {
                    "agent_name": RECON_AGENT.name,
                    "task_description": task_description,
                    "verification": judged,
                    "result": normalized_result,
                }
            ],
            "flag": str(normalized_result.get("flag", "")).strip(),
        }
        self._append_incremental_updates(RECON_AGENT.name, result)
        self._record_stage_result("recon", result)
        self._log_event("recon_completed", result=result)
        findings = result.get("worker_results", [{}])
        findings_count = len(findings[0].get("result", {}).get("findings", [])) if findings else 0
        flag = str(result.get("flag") or "").strip()
        emit_workflow_milestone("recon", "completed",
            summary=self._summarize_stage_result(result) or "侦察完成",
            metrics={"findings_count": findings_count, "has_flag": bool(flag)})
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
        try:
            response = parse_json_response(await self.mapper.run(prompt))
        except Exception:
            emit_workflow_progress("node_completed", agent_name=ATTACK_SURFACE_MAPPER_AGENT.name, data={"status": "error"})
            emit_workflow_milestone("mapper", "failed", summary="攻击面分析失败")
            raise
        emit_workflow_progress("node_completed", agent_name=ATTACK_SURFACE_MAPPER_AGENT.name, data={"status": "done"})
        normalized = normalize_save_payload(response)
        result = {
            "graph_summary": str(response.get("graph_summary") or "").strip(),
            "entry_points": response.get("entry_points") if isinstance(response.get("entry_points"), list) else [],
            "save_to_topology": normalized.get("topology_updates", []),
            "save_to_nodes": normalized.get("node_updates", []),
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
        planning_context = "\n\n".join(
            section
            for section in (
                summarize_scene_catalog(self._refresh_scene_catalog()),
                supervisor_result.get("planning_brief", ""),
                mapper_result.get("graph_summary", ""),
                "\n".join(f"- entry_point: {item}" for item in mapper_result.get("entry_points", []) if str(item).strip()),
            )
            if str(section or "").strip()
        )
        emit_workflow_progress("node_started", agent_name=PLANNER_AGENT.name)
        try:
            path_result = await run_path_planning(
                self.planner,
                self._build_analysis_context(),
                planning_context,
            )
        except Exception:
            emit_workflow_progress("node_completed", agent_name=PLANNER_AGENT.name, data={"status": "error"})
            emit_workflow_milestone("planner", "failed", summary="渗透计划制定失败")
            raise
        if isinstance(path_result.get("plan"), dict):
            path_result["plan"] = self._sanitize_plan_for_arena(path_result.get("plan"))
        if not (path_result.get("plan") or {}).get("tasks"):
            path_result["plan"] = self._build_fallback_scheduler_plan(supervisor_result, mapper_result)
        self._append_incremental_updates(PLANNER_AGENT.name, path_result)
        self._record_stage_result("planning", path_result)
        plan_tasks = (path_result.get("plan") or {}).get("tasks") if isinstance(path_result.get("plan"), dict) else []
        self.memory_store.append_decision(
            {
                "stage": "planning",
                "status": "done",
                "summary": f"planner generated {len(plan_tasks) if isinstance(plan_tasks, list) else 0} task(s)",
            }
        )
        self._log_event("planning_completed", result=path_result)
        emit_workflow_progress("node_completed", agent_name=PLANNER_AGENT.name, data={"status": "done"})
        tasks_count = len(plan_tasks) if isinstance(plan_tasks, list) else 0
        emit_workflow_milestone("planner", "completed",
            summary=f"计划就绪，共 {tasks_count} 个任务",
            metrics={"tasks_count": tasks_count})
        return path_result

    async def _execute_planned_task(self, task: Any) -> Dict[str, Any]:
        await wait_if_run_paused()
        task_payload = task.to_dict()
        task_description = task.description.strip()
        strategy_text = render_strategy_instructions(task_payload)
        if strategy_text:
            task_description = f"{task_description}\n\n{strategy_text}"
        owner = self._normalize_task_owner_for_arena(
            str(task.owner or "").strip(),
            task_description,
            stage=str(task.stage or "exploit"),
        )
        task.owner = owner

        skip_info = should_skip_task(self.memory_store, task)
        if skip_info.get("skip"):
            reason = str(skip_info.get("reason") or "equivalent task already executed").strip()
            reject_task_strategy(self.memory_store, task, reason=reason)
            self.memory_store.append_decision(
                {
                    "stage": task.id,
                    "status": "skipped",
                    "summary": reason,
                }
            )
            skipped_result = {
                "findings": [],
                "evidence": [reason],
                "flag": "",
                "error": reason,
                "_task_status": "skipped",
                "_retry": False,
                "_skip_reason": reason,
            }
            record_task_attempt(self.memory_store, task, skipped_result, status="skipped")
            self._sync_structured_state()
            return skipped_result

        raw_result = await self.specialist_worker.run_named_task(
            task_description,
            agent_name=owner,
            context=self._build_analysis_context(),
            branch_id=task.branch_id,
            session_key=task.session_key,
            persist_session=bool(task.session_key),
            execution_scope=task.id,
        )
        parsed_result = parse_json_response(raw_result) or {"findings": [raw_result], "evidence": [], "flag": ""}
        judged = (await self._judge_result(task.id, parsed_result)) if self._should_verify(parsed_result) else self._quick_verify(parsed_result)
        normalized_result = self._record_result_payload(task.id, parsed_result, verification_override=judged)
        normalized_result["assigned_owner"] = owner
        if not normalized_result.get("flag") and str(judged.get("flag") or "").strip():
            normalized_result["flag"] = str(judged.get("flag") or "").strip()

        empty_result = is_empty_result(normalized_result)
        repeated_result = detect_repeated_result(self.memory_store, task, normalized_result)
        task_status = "failed" if normalized_result.get("error") else "done"
        retry_reason = ""
        should_retry = False

        retry_mode = str(task.retry_policy.on or "manual").strip().lower()
        if retry_mode == "empty_or_duplicate":
            if empty_result:
                should_retry = True
                retry_reason = "empty_result"
            elif repeated_result.get("stalled"):
                should_retry = True
                retry_reason = "duplicate_result"
        elif retry_mode == "empty" and empty_result:
            should_retry = True
            retry_reason = "empty_result"

        if repeated_result.get("stalled"):
            stall_message = str(repeated_result.get("message") or "").strip()
            reject_task_strategy(self.memory_store, task, reason=stall_message)
            task_status = "stalled"
            normalized_result.setdefault("evidence", [])
            if stall_message and stall_message not in normalized_result["evidence"]:
                normalized_result["evidence"].append(stall_message)

        if empty_result and not repeated_result.get("stalled") and not normalized_result.get("error"):
            task_status = "failed"

        normalized_result["_retry"] = bool(should_retry)
        normalized_result["_retry_reason"] = retry_reason
        normalized_result["_task_status"] = "retrying" if should_retry else task_status

        record_task_attempt(
            self.memory_store,
            task,
            normalized_result,
            status="retrying" if should_retry else task_status,
        )
        self.memory_store.append_decision(
            {
                "stage": task.id,
                "status": "retrying" if should_retry else task_status,
                "summary": (
                    f"{task.strategy or owner}: retry because {retry_reason}"
                    if should_retry
                    else str(repeated_result.get("message") or f"{task.strategy or owner} completed").strip()
                )[:240],
            }
        )
        self._refresh_scene_catalog()
        self._sync_structured_state()
        return normalized_result

    async def _run_execution_stage(self, plan_payload: Dict[str, Any] | None = None) -> Dict[str, Any]:
        await wait_if_run_paused()
        plan = Plan.from_dict(plan_payload or {}, default_goal="obtain flag")
        tasks_total = len(plan.tasks) if hasattr(plan, 'tasks') else 0
        emit_workflow_milestone("execution", "started",
            summary=f"开始执行 {tasks_total} 个渗透任务",
            metrics={"tasks_total": tasks_total})

        def _persist_task_graph(graph: dict[str, Any]) -> None:
            self.memory_store.save_task_graph(graph)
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
        self.memory_store.append_decision(
            {
                "stage": "specialist_execution",
                "status": "done",
                "summary": f"scheduled {len(scheduler_result.results)} task result(s)",
            }
        )
        self._log_event("specialist_execution_completed", result=execution_result)
        flags_found = execution_result.get("flags", [])
        completed_count = len(completed_task_ids) if completed_task_ids else 0
        emit_workflow_milestone("execution", "completed",
            summary=f"执行完毕：{completed_count} 个任务完成，{len(flags_found)} 个 flag",
            metrics={"tasks_completed": completed_count, "flags_count": len(flags_found)})
        return execution_result

    async def _run_writeup_stage(self, report_payload: Dict[str, Any]) -> Dict[str, Any]:
        await wait_if_run_paused()
        emit_workflow_milestone("writeup", "started", summary="生成渗透测试报告")
        emit_workflow_progress("node_started", agent_name=WRITEUP_SUBMISSION_AGENT.name)
        try:
            response_text = await self.writeup_agent.run(
                build_writeup_prompt(
                    analysis_context=self._build_analysis_context(),
                    report_payload=report_payload,
                )
            )
        except Exception:
            emit_workflow_progress("node_completed", agent_name=WRITEUP_SUBMISSION_AGENT.name, data={"status": "error"})
            emit_workflow_milestone("writeup", "failed", summary="报告生成失败")
            raise
        emit_workflow_progress("node_completed", agent_name=WRITEUP_SUBMISSION_AGENT.name, data={"status": "done"})
        result = parse_json_response(response_text)
        if not isinstance(result, dict):
            result = {"summary": str(response_text).strip(), "attack_chain": [], "verified_evidence": [], "flag": "", "submission": str(response_text).strip()}
        self._log_event("writeup_completed", result=result)
        emit_workflow_milestone("writeup", "completed",
            summary=str(result.get("summary") or "").strip()[:120] or "报告已生成")
        return result

    async def _run_full_cycle(self, topology_input: str, workflow_id: str) -> Dict[str, Any]:
        self._ensure_target_files(topology_input)
        self._log_event("topology_loaded", topology_path=str(self.topology_file), workflow=workflow_id)
        report = self._build_report(workflow_id)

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

            # ── Stage 1: Supervisor ──
            if skip_until <= 0:
                supervisor_result = await self._run_supervisor_stage()
                self._remember_stage_result(report, "supervisor", supervisor_result)
                self._save_checkpoint(round_num, "supervisor", supervisor_result)
            else:
                supervisor_result = self._load_checkpoint_result(round_num, "supervisor") or supervisor_result

            if self._supervisor_says_halt(supervisor_result):
                self._log_event("supervisor_halt", round=round_num)
                break

            # ── Stage 2: Recon ──
            if skip_until <= 1:
                recon_result = await self._run_recon_stage(supervisor_result)
                self._remember_stage_result(report, "recon", recon_result)
                self._save_checkpoint(round_num, "recon", recon_result)
            else:
                recon_result = self._load_checkpoint_result(round_num, "recon") or recon_result

            # ── Stage 3: Mapper ──
            if skip_until <= 2:
                mapper_result = await self._run_mapper_stage(supervisor_result, recon_result)
                self._remember_stage_result(report, "attack_surface_mapping", mapper_result)
                self._save_checkpoint(round_num, "mapper", mapper_result)
            else:
                mapper_result = self._load_checkpoint_result(round_num, "mapper") or mapper_result

            # ── Stage 4: Planner ──
            if skip_until <= 3:
                planning_result = await self._run_planner_stage(supervisor_result, mapper_result)
                self._remember_stage_result(report, "planning", planning_result)
                self._save_checkpoint(round_num, "planner", planning_result)
            else:
                planning_result = self._load_checkpoint_result(round_num, "planner") or planning_result

            # ── Stage 5: Execution ──
            execution_result = await self._run_execution_stage(planning_result.get("plan"))
            self._remember_stage_result(report, "specialist_execution", execution_result)
            self._save_checkpoint(round_num, "execution", execution_result)

            # ── Check stopping conditions ──
            discovered_flags = self.memory_store.load_flags()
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
        return await self._run_full_cycle(topology_input, self.workflow_id)

    async def run(self, topology_input: str) -> Dict[str, Any]:
        return await self.run_workflow(topology_input)

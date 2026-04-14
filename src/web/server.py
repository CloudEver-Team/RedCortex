"""FastAPI Web 服务：负责任务管理 API、后台工作流协程、SSE 事件流和文件预览接口。"""

from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack
import json
import logging
import shutil
import sys
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse

from src.core.orchestrator import SystemOrchestrator
from src.core.knowledge_search import search_knowledge
from src.core.arena_profiles import ARENA_NAME_BY_ID, ARENA_OPTIONS, normalize_arena_id
from src.core.competition_api import (
    CompetitionAPIError,
    CompetitionClient,
    CompetitionConfig,
    CompetitionChallenge,
    build_competition_target,
    extract_flag_candidates,
    mask_token,
    select_challenge_portfolio,
)
from src.core.config import (
    COMPETITION_AGENT_TOKEN,
    COMPETITION_POLL_INTERVAL_SECONDS,
    COMPETITION_RATE_LIMIT_SECONDS,
    COMPETITION_SERVER_URL,
    SETTINGS,
)
from src.core.decision_agent import DecisionAgent
from src.core.sandbox_pool import SandboxPool
from src.core.project_paths import (
    DEFAULT_RUNTIME_DIR,
    DEFAULT_TASK_DATA_ROOT,
    PROJECT_ROOT as CONFIG_PROJECT_ROOT,
)
from src.core.run_events import (
    CURRENT_RUN_ID,
    RUN_AGENT_OUTPUTS,
    RUN_AGENT_STATUS,
    RUN_EVIDENCE,
    RUN_EVENTS,
    RUN_FACTS,
    RUN_FILES,
    RUN_PAUSE_GATES,
    RUN_RESULTS,
    RUN_SCENES,
    RUN_SESSIONS,
    RUN_SUBSCRIBERS,
    RUN_TASK_GRAPH,
    _subscribers_lock,
    emit_workflow_progress,
    init_run_state,
    persist_run_state,
    request_run_pause,
    resume_run,
    restore_run_state,
    set_run_context,
    snapshot_run,
    task_status_from_result,
)
from src.core.sandbox_session import cleanup_run_sandbox_sessions
from src.core.system_health import collect_system_health, strict_startup_enabled, summarize_failed_checks
from src.core.task_store import delete_task, get_task, list_tasks, upsert_task
from src.core.workflow_profiles import (
    WORKFLOW_OPTIONS,
    get_workflow_name,
    normalize_workflow_id,
    resolve_workflow_id,
)
from src.web.sandbox_mcp import sandbox_mcp_app, sandbox_mcp_session_manager

app = FastAPI(title="Penetration Workflow UI")
app.mount("/mcp", sandbox_mcp_app)
logger = logging.getLogger(__name__)
WEB_ROOT = Path(__file__).resolve().parent
PROJECT_ROOT = CONFIG_PROJECT_ROOT.resolve()
TASK_DATA_ROOT = DEFAULT_TASK_DATA_ROOT.resolve()
TRUSTED_FILE_ROOTS = (
    PROJECT_ROOT,
    DEFAULT_RUNTIME_DIR.resolve(),
    TASK_DATA_ROOT,
)
# 保存当前进程内仍在运行的后台任务协程句柄，用于 stop 接口取消任务。
RUN_TASKS: dict[str, asyncio.Task] = {}
COMPETITION_TASK: asyncio.Task | None = None
DA_INSTANCE: DecisionAgent | None = None
DA_TASK: asyncio.Task | None = None
SANDBOX_POOL: SandboxPool = SandboxPool.from_settings(SETTINGS)
COMPETITION_STATE: dict[str, Any] = {
    "running": False,
    "status": "idle",
    "config": {},
    "active_runs": {},
    "submitted_flags": {},
    "last_snapshot": {},
    "last_error": "",
    "started_at": "",
    "updated_at": "",
}
MCP_LIFESPAN_STACK = AsyncExitStack()
MCP_MANAGER_STARTED = False


def _refresh_system_health() -> dict:
    health = collect_system_health()
    app.state.system_health = health
    return health


async def _start_mcp_manager() -> None:
    global MCP_MANAGER_STARTED
    await MCP_LIFESPAN_STACK.enter_async_context(sandbox_mcp_session_manager.run())
    MCP_MANAGER_STARTED = True


async def _stop_mcp_manager() -> None:
    global MCP_MANAGER_STARTED
    if not MCP_MANAGER_STARTED:
        return
    await MCP_LIFESPAN_STACK.aclose()
    MCP_MANAGER_STARTED = False


@app.on_event("startup")
async def startup_mcp_manager() -> None:
    """显式启动挂载 FastMCP 所需的 session manager。"""
    health = _refresh_system_health()
    if health.get("status") != "ok":
        summary = summarize_failed_checks(health)
        logger.error("Startup self-check failed: %s", summary)
        if strict_startup_enabled():
            raise RuntimeError(f"startup self-check failed: {summary}")
        logger.warning("WEB_STRICT_STARTUP=0, continuing in degraded mode")
    await _start_mcp_manager()


@app.on_event("shutdown")
async def shutdown_mcp_manager() -> None:
    """在 Web 服务退出时关闭 FastMCP session manager。"""
    await _stop_competition_runner(cancel_local_tasks=True)
    await _stop_mcp_manager()


def _utcnow_iso() -> str:
    return datetime.now().isoformat()


def _update_competition_state(**values: Any) -> None:
    COMPETITION_STATE.update(values)
    COMPETITION_STATE["updated_at"] = _utcnow_iso()


def _competition_status_payload() -> dict[str, Any]:
    config = dict(COMPETITION_STATE.get("config") or {})
    if config.get("agent_token"):
        config["agent_token"] = mask_token(str(config.get("agent_token") or ""))
    return {
        "running": bool(COMPETITION_STATE.get("running")),
        "status": str(COMPETITION_STATE.get("status") or "idle"),
        "config": config,
        "active_runs": dict(COMPETITION_STATE.get("active_runs") or {}),
        "submitted_flags": dict(COMPETITION_STATE.get("submitted_flags") or {}),
        "last_snapshot": dict(COMPETITION_STATE.get("last_snapshot") or {}),
        "last_error": str(COMPETITION_STATE.get("last_error") or ""),
        "started_at": str(COMPETITION_STATE.get("started_at") or ""),
        "updated_at": str(COMPETITION_STATE.get("updated_at") or ""),
    }


def _coerce_positive_float(value: Any, default: float) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return float(default)
    return parsed if parsed > 0 else float(default)


def _coerce_positive_int(value: Any, default: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return int(default)
    return parsed if parsed > 0 else int(default)


def _extract_expected_flag_settings(payload: dict | None = None) -> dict[str, Any]:
    payload = payload or {}
    metadata = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
    expected_flag_count_raw = metadata.get("expected_flag_count", payload.get("expected_flag_count", payload.get("flag_count")))
    expected_flag_count = _coerce_positive_int(expected_flag_count_raw, 1)
    stop_on_first_flag_raw = metadata.get("stop_on_first_flag", payload.get("stop_on_first_flag"))
    if isinstance(stop_on_first_flag_raw, bool):
        stop_on_first_flag = stop_on_first_flag_raw
    else:
        stop_on_first_flag = expected_flag_count <= 1
    return {
        "expected_flag_count": expected_flag_count,
        "stop_on_first_flag": stop_on_first_flag,
    }


class TaskAwareFileHandler(logging.Handler):
    """任务日志 handler：只把当前 run 的日志写进该任务自己的 logs/ 目录。"""

    def __init__(self, task_log_name: str) -> None:
        """记录任务内日志文件名，真正的任务目录从 CURRENT_RUN_ID 动态解析。"""
        super().__init__()
        self.task_log_name = task_log_name

    @staticmethod
    def _append_log_line(log_file: Path, message: str) -> None:
        """把单行日志追加到指定文件，父目录不存在时自动创建。"""
        log_file.parent.mkdir(parents=True, exist_ok=True)
        with log_file.open("a", encoding="utf-8") as file_obj:
            file_obj.write(message + "\n")

    def emit(self, record: logging.LogRecord) -> None:
        """如果当前协程绑定了 run_id，就把日志写入该任务专属日志文件。"""
        try:
            run_id = CURRENT_RUN_ID.get().strip()
            workspace_dir = str(RUN_RESULTS.get(run_id, {}).get("workspace_dir", "")).strip()
            if not run_id or not workspace_dir:
                return
            # 任务日志路径由 workspace_dir/logs/{task_log_name} 组成，实现按任务隔离查看。
            task_log_file = Path(workspace_dir) / "logs" / self.task_log_name
            self._append_log_line(task_log_file, self.format(record))
        except Exception:
            self.handleError(record)

# Web 服务启动阶段先配置 root logger 和 agent_output logger，后续后台协程共用这一套 handler。
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    handlers=[
        TaskAwareFileHandler("system.log"),
        logging.StreamHandler(sys.stdout),
    ],
    force=True,
)

agent_output_logger = logging.getLogger("agent_output")
agent_output_logger.handlers.clear()
agent_output_logger.setLevel(logging.INFO)
# agent_output 不向上传播到 root logger，避免同一条 agent 原始输出重复写 system.log。
agent_output_logger.propagate = False
agent_handler = TaskAwareFileHandler("agent_output.log")
agent_handler.setFormatter(logging.Formatter("%(asctime)s - %(message)s"))
agent_output_logger.addHandler(agent_handler)


def _files_dir_from_record(record: dict) -> str:
    """兼容历史 input_dir 字段，统一返回任务文件目录。"""
    return str(record.get("files_dir") or record.get("input_dir") or "")


def _sync_task_record(task_id: str) -> dict:
    """把 RUN_RESULTS 中的最新任务状态同步到 task_index.json，并返回写回后的任务记录。"""
    result = RUN_RESULTS.get(task_id, {})
    payload = {
        "task_name": str(result.get("task_name") or task_id),
        "target": str(result.get("target", "")),
        "workflow": resolve_workflow_id(result.get("workflow"), arena=result.get("arena")),
        "workflow_name": str(result.get("workflow_name") or get_workflow_name(result.get("workflow"), arena=result.get("arena"))),
        "arena": str(result.get("arena", "")),
        "arena_name": str(result.get("arena_name", "")),
        "status": task_status_from_result(result),
        "success": bool(result.get("success")),
        "running": bool(result.get("running")),
        "flag": str(result.get("flag", "")).strip(),
        "flag_count": int(result.get("flag_count") or len(result.get("flags") or []) or (1 if str(result.get("flag", "")).strip() else 0)),
        "expected_flag_count": int(result.get("expected_flag_count") or 1),
        "stop_on_first_flag": bool(result.get("stop_on_first_flag")),
        "round_index": int(result.get("round_index") or 0),
        "error": str(result.get("error", "")),
        "workspace_dir": str(result.get("workspace_dir", "")),
        "files_dir": _files_dir_from_record(result),
        "runtime_dir": str(result.get("runtime_dir", "")),
        "created_at": str(result.get("created_at", "")),
    }
    return upsert_task(task_id, payload)


def _restore_persisted_tasks() -> None:
    """服务启动时把历史任务索引和 run_state 快照恢复进内存，保证重启后还能浏览旧任务。"""
    for task in list_tasks():
        task_id = str(task.get("task_id", "")).strip()
        workspace_dir = str(task.get("workspace_dir", "")).strip()
        if not task_id or not workspace_dir:
            continue
        # 历史任务不会自动恢复后台协程，只恢复快照并统一标记为非 running。
        restore_run_state(task_id, workspace_dir)
        RUN_RESULTS.setdefault(task_id, {}).update(
            {
                "task_name": str(task.get("task_name") or task_id),
                "target": str(task.get("target", "")),
                "workflow": resolve_workflow_id(task.get("workflow"), arena=task.get("arena")),
                "workflow_name": str(task.get("workflow_name") or get_workflow_name(task.get("workflow"), arena=task.get("arena"))),
                "arena": str(task.get("arena") or ""),
                "arena_name": str(task.get("arena_name") or ""),
                "expected_flag_count": int(task.get("expected_flag_count") or 1),
                "stop_on_first_flag": bool(task.get("stop_on_first_flag")),
                "running": False,
                "paused": False,
                "pause_requested": False,
                "workspace_dir": workspace_dir,
                "files_dir": _files_dir_from_record(task),
                "runtime_dir": str(task.get("runtime_dir", "")),
                "created_at": str(task.get("created_at", "")),
            }
        )
        _sync_task_record(task_id)


def _ensure_task_state(task_id: str) -> None:
    """确保 task_id 已在当前进程内存中；若没有，则尝试从 task_index/run_state 延迟加载。"""
    if task_id in RUN_RESULTS:
        return
    task = get_task(task_id)
    workspace_dir = str(task.get("workspace_dir", "")).strip()
    if not task or not workspace_dir:
        raise HTTPException(status_code=404, detail="task_id 不存在")
    restore_run_state(task_id, workspace_dir)
    RUN_RESULTS.setdefault(task_id, {}).update(
        {
            "task_name": str(task.get("task_name") or task_id),
            "target": str(task.get("target", "")),
            "workflow": resolve_workflow_id(task.get("workflow"), arena=task.get("arena")),
            "workflow_name": str(task.get("workflow_name") or get_workflow_name(task.get("workflow"), arena=task.get("arena"))),
            "arena": str(task.get("arena") or ""),
            "arena_name": str(task.get("arena_name") or ""),
            "expected_flag_count": int(task.get("expected_flag_count") or 1),
            "stop_on_first_flag": bool(task.get("stop_on_first_flag")),
            "paused": False,
            "pause_requested": False,
            "workspace_dir": workspace_dir,
            "files_dir": _files_dir_from_record(task),
            "runtime_dir": str(task.get("runtime_dir", "")),
            "created_at": str(task.get("created_at", "")),
        }
    )


def _drop_task_runtime_state(task_id: str) -> None:
    """删除任务在当前进程内的所有缓存状态和后台协程句柄。"""
    RUN_EVENTS.pop(task_id, None)
    RUN_AGENT_OUTPUTS.pop(task_id, None)
    RUN_AGENT_STATUS.pop(task_id, None)
    RUN_FILES.pop(task_id, None)
    RUN_FACTS.pop(task_id, None)
    RUN_EVIDENCE.pop(task_id, None)
    RUN_SCENES.pop(task_id, None)
    RUN_TASK_GRAPH.pop(task_id, None)
    RUN_SESSIONS.pop(task_id, None)
    RUN_PAUSE_GATES.pop(task_id, None)
    with _subscribers_lock:
        RUN_SUBSCRIBERS.pop(task_id, None)
    RUN_RESULTS.pop(task_id, None)
    RUN_TASKS.pop(task_id, None)


_restore_persisted_tasks()


def _build_task_creation_payload(payload: dict) -> dict[str, Any]:
    target = str(payload.get("target", "")).strip()
    if not target:
        raise HTTPException(status_code=400, detail="任务目标不能为空")
    if Path(target).exists():
        raise HTTPException(status_code=400, detail="不支持本地文件路径，请输入目标地址或任务描述")

    task_name = str(payload.get("task_name") or target).strip()
    try:
        workflow = normalize_workflow_id(payload.get("workflow") or payload.get("arena"))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    raw_arena = str(payload.get("arena", "")).strip()
    try:
        arena = normalize_arena_id(raw_arena)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    arena_name = ARENA_NAME_BY_ID.get(arena, "")

    metadata = dict(payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {})
    metadata.update(_extract_expected_flag_settings(payload))
    return {
        "target": target,
        "task_name": task_name,
        "workflow": workflow,
        "workflow_name": get_workflow_name(workflow),
        "arena": arena,
        "arena_name": arena_name,
        "metadata": dict(metadata or {}),
    }


def _create_task_run(payload: dict) -> dict[str, Any]:
    prepared = _build_task_creation_payload(payload)
    target = prepared["target"]
    task_name = prepared["task_name"]
    workflow = prepared["workflow"]
    workflow_name = prepared["workflow_name"]
    arena = prepared["arena"]
    arena_name = prepared["arena_name"]
    metadata = prepared["metadata"]

    run_id = f"task-{datetime.now().strftime('%Y%m%d-%H%M%S')}-{uuid4().hex[:8]}"
    run_workspace_dir = TASK_DATA_ROOT / run_id
    run_files_dir = run_workspace_dir / "files"
    run_runtime_dir = run_workspace_dir / "runtime"
    created_at = _utcnow_iso()

    init_run_state(run_id)
    RUN_RESULTS[run_id].update(
        {
            "task_name": task_name,
            "target": target,
            "workflow": workflow,
            "workflow_name": workflow_name,
            "arena": arena,
            "arena_name": arena_name,
            "workspace_dir": str(run_workspace_dir),
            "files_dir": str(run_files_dir),
            "runtime_dir": str(run_runtime_dir),
            "created_at": created_at,
            "expected_flag_count": int(metadata.get("expected_flag_count") or 1),
            "stop_on_first_flag": bool(metadata.get("stop_on_first_flag")),
            **metadata,
        }
    )
    persist_run_state(run_id)
    _sync_task_record(run_id)

    async def workflow_task() -> None:
        round_index = 0
        # 分配独立沙箱容器（排队等待空闲容器）
        sandbox_mcp_url = await SANDBOX_POOL.allocate(run_id)
        try:
            orchestrator = SystemOrchestrator(
                files_dir=run_files_dir,
                runtime_dir=run_runtime_dir,
                workflow_id=workflow,
                arena_id=arena,
                expected_flag_count=int(metadata.get("expected_flag_count") or 1),
                stop_on_first_flag=bool(metadata.get("stop_on_first_flag")),
                mcp_base_url=sandbox_mcp_url,
            )
            while True:
                round_index += 1
                set_run_context(run_id, round_index)
                logger.info("workflow_round_started=%s run_id=%s", round_index, run_id)
                result = await orchestrator.run_workflow(target)
                RUN_RESULTS[run_id].update(
                    {
                        "task_name": task_name,
                        "target": target,
                        "workflow": workflow,
                        "workflow_name": workflow_name,
                        "arena": arena,
                        "arena_name": arena_name,
                        "workspace_dir": str(run_workspace_dir),
                        "files_dir": str(run_files_dir),
                        "runtime_dir": str(run_runtime_dir),
                        "running": not bool(result.get("success")),
                        "paused": False,
                        "pause_requested": False,
                        "success": bool(result.get("success")),
                        "flag": str(result.get("flag", "")).strip(),
                        "flags": result.get("flags") if isinstance(result.get("flags"), list) else [],
                        "flag_count": int(result.get("flag_count") or len(result.get("flags") or []) or (1 if str(result.get("flag", "")).strip() else 0)),
                        "expected_flag_count": int(metadata.get("expected_flag_count") or 1),
                        "stop_on_first_flag": bool(metadata.get("stop_on_first_flag")),
                        "round_index": round_index,
                        "result": result,
                        **metadata,
                    }
                )
                persist_run_state(run_id)
                _sync_task_record(run_id)
                logger.info("workflow_round_result=%s run_id=%s result=%s", round_index, run_id, result)
                if result.get("success"):
                    break
        except asyncio.CancelledError:
            set_run_context(run_id, max(round_index, 1))
            RUN_RESULTS[run_id].update(
                {
                    "task_name": task_name,
                    "target": target,
                    "workflow": workflow,
                    "workflow_name": workflow_name,
                    "arena": arena,
                    "arena_name": arena_name,
                    "workspace_dir": str(run_workspace_dir),
                    "files_dir": str(run_files_dir),
                    "runtime_dir": str(run_runtime_dir),
                    "running": False,
                    "paused": False,
                    "pause_requested": False,
                    "success": False,
                    "cancelled": True,
                    "flag": "",
                    "round_index": max(round_index, 1),
                    "expected_flag_count": int(metadata.get("expected_flag_count") or 1),
                    "stop_on_first_flag": bool(metadata.get("stop_on_first_flag")),
                    "error": "",
                    **metadata,
                }
            )
            persist_run_state(run_id)
            _sync_task_record(run_id)
            logger.info("workflow_cancelled run_id=%s", run_id)
            emit_workflow_progress("run_cancelled", data={"status": "stopped"})
        except Exception as exc:
            set_run_context(run_id, max(round_index, 1))
            RUN_RESULTS[run_id].update(
                {
                    "task_name": task_name,
                    "target": target,
                    "workflow": workflow,
                    "workflow_name": workflow_name,
                    "arena": arena,
                    "arena_name": arena_name,
                    "workspace_dir": str(run_workspace_dir),
                    "files_dir": str(run_files_dir),
                    "runtime_dir": str(run_runtime_dir),
                    "running": False,
                    "paused": False,
                    "pause_requested": False,
                    "success": False,
                    "cancelled": False,
                    "flag": "",
                    "round_index": max(round_index, 1),
                    "expected_flag_count": int(metadata.get("expected_flag_count") or 1),
                    "stop_on_first_flag": bool(metadata.get("stop_on_first_flag")),
                    "error": repr(exc),
                    **metadata,
                }
            )
            persist_run_state(run_id)
            _sync_task_record(run_id)
            logger.exception("workflow_failed run_id=%s", run_id)
            emit_workflow_progress("run_failed", data={"error": repr(exc)})
        else:
            set_run_context(run_id, max(round_index, 1))
            RUN_RESULTS[run_id]["running"] = False
            RUN_RESULTS[run_id]["paused"] = False
            RUN_RESULTS[run_id]["pause_requested"] = False
            RUN_RESULTS[run_id]["cancelled"] = False
            persist_run_state(run_id)
            _sync_task_record(run_id)
            emit_workflow_progress(
                "run_finished",
                data={
                    "success": True,
                    "flag": str(RUN_RESULTS[run_id].get("flag", "")).strip(),
                },
            )
        finally:
            # 释放沙箱容器
            try:
                SANDBOX_POOL.release(run_id)
            except Exception:
                logger.exception("failed to release sandbox for run %s", run_id)

    RUN_TASKS[run_id] = asyncio.create_task(workflow_task())
    return {"task_id": run_id, "run_id": run_id, "task": get_task(run_id)}


async def _cancel_task_run(task_id: str) -> dict[str, Any]:
    _ensure_task_state(task_id)
    task = RUN_TASKS.get(task_id)
    if task is None or task.done():
        RUN_RESULTS[task_id]["running"] = False
        persist_run_state(task_id)
        return _sync_task_record(task_id)

    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    cleanup_run_sandbox_sessions(task_id)
    if (
        not RUN_RESULTS.get(task_id, {}).get("cancelled")
        and not RUN_RESULTS.get(task_id, {}).get("success")
        and not RUN_RESULTS.get(task_id, {}).get("error")
    ):
        set_run_context(task_id, int(RUN_RESULTS[task_id].get("round_index") or 1))
        RUN_RESULTS[task_id]["cancelled"] = True
        RUN_RESULTS[task_id]["paused"] = False
        RUN_RESULTS[task_id]["pause_requested"] = False
        emit_workflow_progress("run_cancelled", data={"status": "stopped"})
    RUN_RESULTS[task_id]["running"] = False
    RUN_RESULTS[task_id]["paused"] = False
    RUN_RESULTS[task_id]["pause_requested"] = False
    persist_run_state(task_id)
    return _sync_task_record(task_id)


def _build_competition_config(payload: dict | None = None) -> CompetitionConfig:
    payload = payload or {}
    server_url = str(payload.get("server_url") or COMPETITION_SERVER_URL).strip()
    agent_token = str(payload.get("agent_token") or COMPETITION_AGENT_TOKEN).strip()
    if not server_url:
        raise HTTPException(status_code=400, detail="缺少比赛服务器地址 server_url")
    if not agent_token:
        raise HTTPException(status_code=400, detail="缺少比赛 Agent Token")
    return CompetitionConfig(
        server_url=server_url,
        agent_token=agent_token,
        rate_limit_seconds=_coerce_positive_float(payload.get("rate_limit_seconds"), COMPETITION_RATE_LIMIT_SECONDS),
        poll_interval_seconds=_coerce_positive_float(payload.get("poll_interval_seconds"), COMPETITION_POLL_INTERVAL_SECONDS),
        workflow_id=str(payload.get("workflow") or "").strip(),
        arena_id=normalize_arena_id(str(payload.get("arena") or "").strip()),
    )


async def _submit_competition_flags(
    client: CompetitionClient,
    challenge_code: str,
    run_result: dict[str, Any],
) -> list[dict[str, Any]]:
    submissions: list[dict[str, Any]] = []
    submitted_flags = COMPETITION_STATE.setdefault("submitted_flags", {}).setdefault(challenge_code, [])
    for flag in extract_flag_candidates(run_result):
        if flag in submitted_flags:
            continue
        try:
            response = await asyncio.to_thread(client.submit_flag, challenge_code, flag)
        except Exception as exc:
            submissions.append({"flag": flag, "error": repr(exc), "correct": False})
            continue
        if bool(response.get("correct")):
            submitted_flags.append(flag)
        submissions.append({"flag": flag, **response})
    return submissions


async def _stop_remote_challenge(client: CompetitionClient, challenge_code: str) -> None:
    try:
        await asyncio.to_thread(client.stop_challenge, challenge_code)
    except CompetitionAPIError as exc:
        logger.warning("competition stop_challenge failed code=%s error=%s", challenge_code, exc)


async def _reap_finished_competition_runs(client: CompetitionClient) -> bool:
    refreshed = False
    active_runs = dict(COMPETITION_STATE.get("active_runs") or {})
    for challenge_code, payload in active_runs.items():
        run_id = str(payload.get("run_id") or "").strip()
        if not run_id:
            COMPETITION_STATE["active_runs"].pop(challenge_code, None)
            refreshed = True
            continue
        result = RUN_RESULTS.get(run_id, {})
        task = RUN_TASKS.get(run_id)
        if task is not None and not task.done() and result.get("running"):
            continue
        submissions = await _submit_competition_flags(client, challenge_code, result)
        await _stop_remote_challenge(client, challenge_code)
        task_record = COMPETITION_STATE["active_runs"].pop(challenge_code, {})
        task_record.update(
            {
                "run_id": run_id,
                "status": task_status_from_result(result),
                "success": bool(result.get("success")),
                "flags": extract_flag_candidates(result),
                "submissions": submissions,
                "completed_at": _utcnow_iso(),
            }
        )
        logger.info("competition challenge completed code=%s task=%s submissions=%s", challenge_code, run_id, submissions)
        refreshed = True
    return refreshed


async def _stop_unmanaged_running_challenges(client: CompetitionClient, challenges: list[CompetitionChallenge]) -> None:
    managed_codes = set(COMPETITION_STATE.get("active_runs") or {})
    for challenge in challenges:
        if not challenge.is_running or challenge.code in managed_codes or challenge.is_solved:
            continue
        await _stop_remote_challenge(client, challenge.code)


async def _launch_competition_challenge(client: CompetitionClient, challenge: CompetitionChallenge, config: CompetitionConfig) -> None:
    start_payload = {"entrypoint": list(challenge.entrypoint), "already_completed": False}
    if not challenge.is_running or not challenge.entrypoint:
        start_payload = await asyncio.to_thread(client.start_challenge, challenge.code)
    if bool(start_payload.get("already_completed")):
        return
    entrypoints = list(start_payload.get("entrypoint") or [])
    hint = ""
    try:
        hint = await asyncio.to_thread(client.view_hint, challenge.code)
    except CompetitionAPIError as exc:
        logger.warning("competition hint failed code=%s error=%s", challenge.code, exc)
    task_payload = {
        "task_name": f"[{challenge.difficulty}] {challenge.title} ({challenge.code})",
        "target": build_competition_target(challenge, entrypoints=entrypoints, hint=hint),
        "workflow": config.workflow_id,
        "arena": config.arena_id,
        "metadata": {
            "source": "competition",
            "challenge_code": challenge.code,
            "challenge_title": challenge.title,
            "challenge_difficulty": challenge.difficulty,
            "challenge_level": challenge.level,
            "expected_flag_count": challenge.flag_count or 1,
            "stop_on_first_flag": (challenge.flag_count or 1) <= 1,
            "challenge_entrypoints": entrypoints,
            "challenge_hint": hint,
        },
    }
    created = _create_task_run(task_payload)
    COMPETITION_STATE.setdefault("active_runs", {})[challenge.code] = {
        "run_id": created["run_id"],
        "task_id": created["task_id"],
        "task_name": task_payload["task_name"],
        "difficulty": challenge.difficulty,
        "title": challenge.title,
        "entrypoints": entrypoints,
        "hint": hint,
        "started_at": _utcnow_iso(),
        "status": "running",
    }
    logger.info("competition challenge started code=%s run_id=%s", challenge.code, created["run_id"])


async def _competition_reconcile_once(client: CompetitionClient, config: CompetitionConfig) -> None:
    snapshot = await asyncio.to_thread(client.list_challenges)
    challenges = list(snapshot.get("challenges") or [])
    COMPETITION_STATE["last_snapshot"] = {
        "current_level": snapshot.get("current_level", 0),
        "total_challenges": snapshot.get("total_challenges", len(challenges)),
        "solved_challenges": snapshot.get("solved_challenges", 0),
        "challenges": [
            {
                "code": item.code,
                "title": item.title,
                "difficulty": item.difficulty,
                "level": item.level,
                "flag_count": item.flag_count,
                "flag_got_count": item.flag_got_count,
                "instance_status": item.instance_status,
                "entrypoint": list(item.entrypoint),
            }
            for item in challenges
        ],
    }

    refreshed = await _reap_finished_competition_runs(client)
    if refreshed:
        snapshot = await asyncio.to_thread(client.list_challenges)
        challenges = list(snapshot.get("challenges") or [])
        COMPETITION_STATE["last_snapshot"] = {
            "current_level": snapshot.get("current_level", 0),
            "total_challenges": snapshot.get("total_challenges", len(challenges)),
            "solved_challenges": snapshot.get("solved_challenges", 0),
            "challenges": [
                {
                    "code": item.code,
                    "title": item.title,
                    "difficulty": item.difficulty,
                    "level": item.level,
                    "flag_count": item.flag_count,
                    "flag_got_count": item.flag_got_count,
                    "instance_status": item.instance_status,
                    "entrypoint": list(item.entrypoint),
                }
                for item in challenges
            ],
        }

    await _stop_unmanaged_running_challenges(client, challenges)

    selected = select_challenge_portfolio(
        challenges,
        active_runs=COMPETITION_STATE.get("active_runs") or {},
        limit=3,
    )
    for challenge in selected:
        if len(COMPETITION_STATE.get("active_runs") or {}) >= 3:
            break
        try:
            await _launch_competition_challenge(client, challenge, config)
        except Exception as exc:
            logger.exception("competition challenge launch failed code=%s", challenge.code)
            _update_competition_state(last_error=f"launch {challenge.code} failed: {exc!r}")


async def _competition_loop(config: CompetitionConfig) -> None:
    client = CompetitionClient(config)
    _update_competition_state(
        running=True,
        status="running",
        config={
            "server_url": config.server_url,
            "agent_token": config.agent_token,
            "workflow_id": config.workflow_id,
            "arena_id": config.arena_id,
            "rate_limit_seconds": config.rate_limit_seconds,
            "poll_interval_seconds": config.poll_interval_seconds,
        },
        active_runs={},
        submitted_flags={},
        last_snapshot={},
        last_error="",
        started_at=_utcnow_iso(),
    )
    # 启动延迟
    delay_sec = SETTINGS.competition.start_delay_min * 60
    if delay_sec > 0:
        _update_competition_state(status=f"waiting ({SETTINGS.competition.start_delay_min}min)")
        logger.info("competition loop: waiting %d min before starting", SETTINGS.competition.start_delay_min)
        await asyncio.sleep(delay_sec)
    try:
        while True:
            await _competition_reconcile_once(client, config)
            _update_competition_state(status="running")
            await asyncio.sleep(max(1.0, float(config.poll_interval_seconds)))
    except asyncio.CancelledError:
        _update_competition_state(running=False, status="stopped")
        raise
    except Exception as exc:
        logger.exception("competition loop failed")
        _update_competition_state(running=False, status="failed", last_error=repr(exc))
        raise


async def _stop_competition_runner(*, cancel_local_tasks: bool = True) -> dict[str, Any]:
    global COMPETITION_TASK
    config_payload = dict(COMPETITION_STATE.get("config") or {})
    remote_client: CompetitionClient | None = None
    if config_payload.get("server_url") and config_payload.get("agent_token"):
        try:
            remote_client = CompetitionClient(
                CompetitionConfig(
                    server_url=str(config_payload.get("server_url") or "").strip(),
                    agent_token=str(config_payload.get("agent_token") or "").strip(),
                    rate_limit_seconds=float(config_payload.get("rate_limit_seconds") or COMPETITION_RATE_LIMIT_SECONDS),
                    poll_interval_seconds=float(config_payload.get("poll_interval_seconds") or COMPETITION_POLL_INTERVAL_SECONDS),
                    workflow_id=str(config_payload.get("workflow_id") or "").strip(),
                    arena_id=str(config_payload.get("arena_id") or "").strip(),
                )
            )
        except Exception:
            remote_client = None
    if cancel_local_tasks:
        for challenge_code, payload in list((COMPETITION_STATE.get("active_runs") or {}).items()):
            run_id = str(payload.get("run_id") or "").strip()
            if run_id:
                try:
                    await _cancel_task_run(run_id)
                except Exception:
                    logger.exception("failed to cancel competition-managed task %s", run_id)
            if remote_client is not None:
                await _stop_remote_challenge(remote_client, challenge_code)
    task = COMPETITION_TASK
    COMPETITION_TASK = None
    if task is not None and not task.done():
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
    _update_competition_state(running=False, status="stopped", active_runs={})
    return _competition_status_payload()


@app.get("/")
async def index() -> FileResponse:
    """返回主任务看板页面。"""
    return FileResponse(WEB_ROOT / "static" / "task_dashboard.html")


@app.get("/knowledge")
async def knowledge_search_page() -> FileResponse:
    """返回知识库检索页面。"""
    return FileResponse(WEB_ROOT / "static" / "knowledge_search.html")


@app.get("/api/workflows")
async def list_workflows() -> JSONResponse:
    """Return selectable workflow profiles for the frontend."""
    return JSONResponse({"workflows": WORKFLOW_OPTIONS})


@app.get("/api/arenas")
async def list_arenas() -> JSONResponse:
    """Return selectable arena profiles for the frontend."""
    return JSONResponse({"arenas": ARENA_OPTIONS})


@app.get("/healthz")
async def healthz() -> JSONResponse:
    """Report runtime readiness for the active toolset and provider chain."""
    health = _refresh_system_health()
    status_code = 200 if health.get("status") == "ok" else 503
    return JSONResponse(health, status_code=status_code)


@app.get("/api/system/health")
async def system_health() -> JSONResponse:
    """Return detailed startup and toolset dependency checks."""
    health = _refresh_system_health()
    status_code = 200 if health.get("status") == "ok" else 503
    return JSONResponse(health, status_code=status_code)


@app.get("/api/sandbox/status")
async def sandbox_status() -> JSONResponse:
    """返回沙箱容器池状态。"""
    slots = SANDBOX_POOL.get_status()
    return JSONResponse({
        "pool_size": SANDBOX_POOL.pool_size,
        "waiting": SANDBOX_POOL.waiting_count,
        "slots": slots,
    })


@app.get("/api/competition/status")
async def competition_status() -> JSONResponse:
    """Return the current autonomous competition runner status."""
    return JSONResponse({"competition": _competition_status_payload()})


@app.post("/api/competition/start")
async def start_competition(payload: dict | None = None) -> JSONResponse:
    """Start autonomous competition mode: hard + medium + easy in parallel, hints first."""
    global COMPETITION_TASK
    if COMPETITION_TASK is not None and not COMPETITION_TASK.done():
        raise HTTPException(status_code=409, detail="比赛模式已在运行")
    config = _build_competition_config(payload or {})
    _update_competition_state(
        running=True,
        status="starting",
        config={
            "server_url": config.server_url,
            "agent_token": config.agent_token,
            "workflow_id": config.workflow_id,
            "arena_id": config.arena_id,
            "rate_limit_seconds": config.rate_limit_seconds,
            "poll_interval_seconds": config.poll_interval_seconds,
        },
        last_error="",
        started_at=_utcnow_iso(),
    )
    COMPETITION_TASK = asyncio.create_task(_competition_loop(config))
    return JSONResponse({"competition": _competition_status_payload()})


@app.post("/api/competition/stop")
async def stop_competition() -> JSONResponse:
    """Stop autonomous competition mode and cancel competition-managed local tasks."""
    return JSONResponse({"competition": await _stop_competition_runner(cancel_local_tasks=True)})


# ── Decision Agent（顺序逐题竞赛调度器）API ──────────────────────

def _build_decision_agent(payload: dict) -> DecisionAgent:
    """根据请求参数 + config.yml 构建 DecisionAgent 实例。"""
    config = _build_competition_config(payload)
    timeout_min = int(payload.get("challenge_timeout_min", 0)) or SETTINGS.competition.challenge_timeout_min
    order = str(payload.get("order") or SETTINGS.competition.order or "easy_first").strip()
    workflow_id = str(payload.get("workflow") or config.workflow_id or "").strip()
    arena_id = str(payload.get("arena") or config.arena_id or "").strip()

    # 赛区过滤：target_levels 支持列表或逗号分隔字符串，fallback 到配置
    raw_levels = payload.get("target_levels", None)
    if raw_levels is None:
        target_levels = SETTINGS.competition.target_levels
    elif isinstance(raw_levels, str):
        target_levels = tuple(int(x.strip()) for x in raw_levels.split(",") if x.strip().isdigit())
    elif isinstance(raw_levels, (list, tuple)):
        target_levels = tuple(int(x) for x in raw_levels if str(x).strip().isdigit())
    else:
        target_levels = ()

    max_parallel = int(payload.get("max_parallel", 0)) or SETTINGS.competition.max_parallel

    # 进展停滞检测参数
    stall_check_interval = int(payload.get("stall_check_interval_sec", 300))
    stall_max_strikes = int(payload.get("stall_max_strikes", 2))

    client = CompetitionClient(config)

    return DecisionAgent(
        competition_client=client,
        create_task_fn=_create_task_run,
        cancel_task_fn=_cancel_task_run,
        get_run_result_fn=lambda rid: dict(RUN_RESULTS.get(rid) or {}),
        get_run_agent_outputs_fn=lambda rid: dict(RUN_AGENT_OUTPUTS.get(rid) or {}),
        get_run_facts_fn=lambda rid: list(RUN_FACTS.get(rid) or []),
        get_run_evidence_fn=lambda rid: list(RUN_EVIDENCE.get(rid) or []),
        get_run_task_fn=lambda rid: RUN_TASKS.get(rid),
        submit_flags_fn=_submit_competition_flags,
        challenge_timeout_min=timeout_min,
        order=order,
        target_levels=target_levels,
        max_parallel=max_parallel,
        stall_check_interval_sec=stall_check_interval,
        stall_max_strikes=stall_max_strikes,
        data_dir=TASK_DATA_ROOT / "competition",
        workflow_id=workflow_id,
        arena_id=arena_id,
        poll_interval_sec=max(1.0, float(config.poll_interval_seconds)),
        settings=SETTINGS,
    )


@app.post("/api/decision/start")
async def start_decision_agent(payload: dict | None = None) -> JSONResponse:
    """启动顺序逐题竞赛调度器。"""
    global DA_INSTANCE, DA_TASK
    if DA_INSTANCE and DA_INSTANCE.is_running:
        raise HTTPException(status_code=409, detail="竞赛调度器已在运行")
    DA_INSTANCE = _build_decision_agent(payload or {})

    async def _da_wrapper() -> None:
        try:
            await DA_INSTANCE.run()
        except Exception:
            logger.exception("Decision agent crashed")

    DA_TASK = asyncio.create_task(_da_wrapper())
    return JSONResponse({"decision": DA_INSTANCE.get_status()})


@app.post("/api/decision/stop")
async def stop_decision_agent() -> JSONResponse:
    """停止竞赛调度器（当前题目完成后停止）。"""
    if not DA_INSTANCE:
        raise HTTPException(status_code=404, detail="没有运行中的竞赛调度器")
    DA_INSTANCE.stop()
    return JSONResponse({"decision": DA_INSTANCE.get_status(), "message": "已发送停止信号"})


@app.get("/api/decision/status")
async def decision_agent_status() -> JSONResponse:
    """获取竞赛调度器状态。"""
    if not DA_INSTANCE:
        return JSONResponse({"decision": {"running": False, "challenges": [], "total": 0}})
    return JSONResponse({"decision": DA_INSTANCE.get_status()})


@app.get("/api/decision/logs")
async def decision_agent_logs(
    since: float = Query(0.0),
    limit: int = Query(200),
) -> JSONResponse:
    """获取竞赛调度器决策日志。"""
    if not DA_INSTANCE:
        return JSONResponse({"logs": []})
    return JSONResponse({"logs": DA_INSTANCE.get_logs(since=since, limit=limit)})


@app.post("/api/knowledge/search")
async def api_knowledge_search(payload: dict) -> JSONResponse:
    """执行本地知识库检索，供前端知识库页面调用。"""
    query = str(payload.get("query", "")).strip()
    task_context = str(payload.get("task_context", "")).strip()
    sources = payload.get("sources")
    max_docs = payload.get("max_docs", 3)
    result = search_knowledge(
        query=query,
        task_context=task_context,
        max_docs=max_docs,
        sources=sources,
    )
    return JSONResponse(result)


@app.post("/api/tasks")
async def create_task(payload: dict) -> JSONResponse:
    """创建一个新任务 workspace，初始化 run 状态，并异步启动后台工作流。"""
    return JSONResponse(_create_task_run(payload))


@app.get("/api/tasks")
async def get_tasks() -> JSONResponse:
    """返回任务列表；返回前先把内存态同步到 task_index.json，保证状态尽量最新。"""
    for task_id in list(RUN_RESULTS.keys()):
        _sync_task_record(task_id)
    return JSONResponse({"tasks": list_tasks()})


@app.get("/api/tasks/{task_id}")
async def get_task_detail(task_id: str) -> JSONResponse:
    """返回单个任务元数据；若该任务尚未加载进内存，则先从磁盘恢复。"""
    _ensure_task_state(task_id)
    return JSONResponse({"task": _sync_task_record(task_id)})


@app.post("/api/tasks/{task_id}/stop")
async def stop_task(task_id: str) -> JSONResponse:
    """终止一个正在运行的后台任务协程；已结束任务则只做一次状态同步。"""
    return JSONResponse({"task": await _cancel_task_run(task_id)})


@app.post("/api/tasks/{task_id}/pause")
async def pause_task(task_id: str) -> JSONResponse:
    """请求任务在下一个安全点暂停；不会强行中断当前正在执行的 agent。"""
    _ensure_task_state(task_id)
    task = RUN_TASKS.get(task_id)
    if task is None or task.done():
        raise HTTPException(status_code=409, detail="任务未在运行，无法暂停")
    if RUN_RESULTS.get(task_id, {}).get("success") or RUN_RESULTS.get(task_id, {}).get("error"):
        raise HTTPException(status_code=409, detail="任务已结束，无法暂停")

    request_run_pause(task_id)
    return JSONResponse({"task": _sync_task_record(task_id)})


@app.post("/api/tasks/{task_id}/resume")
async def resume_task(task_id: str) -> JSONResponse:
    """恢复一个已暂停或待暂停的任务，让后台协程从安全点继续执行。"""
    _ensure_task_state(task_id)
    task = RUN_TASKS.get(task_id)
    if task is None or task.done():
        raise HTTPException(status_code=409, detail="任务未在当前进程内运行，无法恢复")

    was_paused = resume_run(task_id)
    if was_paused:
        set_run_context(task_id, int(RUN_RESULTS[task_id].get("round_index") or 1))
        emit_workflow_progress("run_resumed", data={"status": "running"})
    return JSONResponse({"task": _sync_task_record(task_id)})


@app.delete("/api/tasks/{task_id}")
async def remove_task(task_id: str) -> JSONResponse:
    """删除已停止任务：先删索引和内存态，再删该任务 workspace 目录。"""
    _ensure_task_state(task_id)
    task = RUN_TASKS.get(task_id)
    if task is not None and not task.done():
        raise HTTPException(status_code=409, detail="任务运行中，请先终止后再删除")

    workspace_dir = str(RUN_RESULTS.get(task_id, {}).get("workspace_dir", "")).strip()
    cleanup_run_sandbox_sessions(task_id)
    delete_task(task_id)
    _drop_task_runtime_state(task_id)
    if workspace_dir:
        shutil.rmtree(workspace_dir, ignore_errors=True)
    return JSONResponse({"task_id": task_id, "deleted": True})


@app.get("/api/tasks/{task_id}/snapshot")
async def get_task_snapshot(task_id: str) -> JSONResponse:
    """返回任务首屏快照：节点状态、历史输出、文件列表、最终结果、last_event_id。"""
    _ensure_task_state(task_id)
    return JSONResponse(snapshot_run(task_id))


@app.get("/api/tasks/{task_id}/events")
async def stream_task_events(
    task_id: str,
    after_event_id: int = Query(0, ge=0),
) -> StreamingResponse:
    """SSE 增量事件流：先补发 after_event_id 之后的历史事件，再持续推送新事件直到任务终态。"""
    _ensure_task_state(task_id)

    queue: asyncio.Queue = asyncio.Queue()
    with _subscribers_lock:
        RUN_SUBSCRIBERS.setdefault(task_id, []).append(queue)

    async def event_stream():
        """SSE 生成器：负责历史事件补发、新事件阻塞等待、终态事件后自动退出。"""
        seen_event_ids = set()
        try:
            for event in RUN_EVENTS.get(task_id, []):
                event_id = int(event.get("event_id") or 0)
                if event_id <= after_event_id:
                    continue
                # 服务端也做一层去重，防止补发历史事件后又从队列收到同一 event_id。
                seen_event_ids.add(event_id)
                yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"

            if not RUN_RESULTS.get(task_id, {}).get("running", False):
                # 历史任务已结束时，补完快照之后直接关闭 SSE 连接。
                return

            while True:
                event = await queue.get()
                event_id = event.get("event_id")
                if event_id in seen_event_ids:
                    continue
                seen_event_ids.add(event_id)
                yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
                if (
                    event.get("event_type") == "workflow_progress"
                    and event.get("event_name") in {"run_finished", "run_failed", "run_cancelled"}
                ):
                    # 终态事件发完就退出生成器，浏览器端 EventSource 会自动结束。
                    return
        finally:
            with _subscribers_lock:
                sub_list = RUN_SUBSCRIBERS.get(task_id, [])
                if queue in sub_list:
                    sub_list.remove(queue)

    return StreamingResponse(event_stream(), media_type="text/event-stream")


@app.get("/api/files")
async def read_project_file(path: str = Query(...)) -> JSONResponse:
    """读取项目内文本文件内容，供前端文件面板预览 topology.md / node_id.md / 日志快照。"""
    file_path = Path(path).resolve()
    if not any(
        trusted_root == file_path or trusted_root in file_path.parents
        for trusted_root in TRUSTED_FILE_ROOTS
    ):
        # 限制只能读项目根、任务目录、runtime 模板目录或日志目录内文件，避免接口变成任意路径读取。
        raise HTTPException(status_code=400, detail="只能读取当前项目配置允许的文件")
    if not file_path.exists() or not file_path.is_file():
        raise HTTPException(status_code=404, detail="文件不存在")
    return JSONResponse(
        {
            "file_path": str(file_path),
            "content": file_path.read_text(encoding="utf-8"),
        }
    )

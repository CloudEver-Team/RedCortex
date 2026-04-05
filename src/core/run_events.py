"""运行态事件中心：按 run_id 维护前端看板需要的状态、日志、文件列表和持久化快照。"""

from __future__ import annotations

import asyncio
import json
from contextvars import ContextVar
from datetime import datetime
from pathlib import Path
from typing import Any, Dict

from src.core.worker_runtime import EXPLOIT_WORKERS, EXPLORE_WORKERS

# ContextVar 用来把“当前协程属于哪个 run/第几轮”挂到异步上下文里，
# 这样日志函数和事件函数不需要层层传 run_id 参数。
CURRENT_RUN_ID: ContextVar[str] = ContextVar("CURRENT_RUN_ID", default="")
CURRENT_ROUND_INDEX: ContextVar[int] = ContextVar("CURRENT_ROUND_INDEX", default=0)

# 下列全局 dict 都按 run_id 分桶保存运行态，Web API/SSE 直接从这些结构读快照和增量事件。
RUN_EVENTS: Dict[str, list[Dict[str, Any]]] = {}
RUN_AGENT_OUTPUTS: Dict[str, Dict[str, list[Dict[str, Any]]]] = {}
RUN_AGENT_STATUS: Dict[str, Dict[str, str]] = {}
RUN_FILES: Dict[str, list[Dict[str, str]]] = {}
RUN_PAUSE_GATES: Dict[str, asyncio.Event] = {}
RUN_SUBSCRIBERS: Dict[str, list[asyncio.Queue]] = {}
RUN_RESULTS: Dict[str, Dict[str, Any]] = {}
RUN_STATE_FILE_NAME = "run_state.json"

WORKFLOW_AGENT_NAMES = [
    "information-gathering-main",
    *EXPLORE_WORKERS.keys(),
    "path-planner",
    "exploitation-main",
    *EXPLOIT_WORKERS.keys(),
    "context-summarizer",
]


def task_status_from_result(result: Dict[str, Any]) -> str:
    """把内部运行态归一化成对外输出和落盘统一使用的 status 字符串。"""
    status_text = str(result.get("status", "")).strip()
    if result.get("running") or status_text == "running":
        return "running"
    if result.get("paused") or status_text == "paused":
        return "paused"
    if result.get("success") or status_text == "success":
        return "success"
    if result.get("cancelled") or status_text == "stopped":
        return "stopped"
    if result.get("error") or status_text == "failed":
        return "failed"
    return "stopped"


def export_run_result(result: Dict[str, Any]) -> Dict[str, Any]:
    """导出给 API/磁盘的结果快照：隐藏内部运行字段，只暴露 status。"""
    exported = dict(result)
    files_dir = str(exported.pop("files_dir", "") or exported.pop("input_dir", "")).strip()
    exported.pop("running", None)
    exported.pop("paused", None)
    exported.pop("pause_requested", None)
    exported["status"] = task_status_from_result(result)
    if files_dir:
        exported["files_dir"] = files_dir
    return exported


def init_run_state(run_id: str) -> None:
    """初始化一个新 run 的内存状态，并立即尝试落第一版 run_state.json。"""
    RUN_EVENTS[run_id] = []
    RUN_AGENT_OUTPUTS[run_id] = {agent_name: [] for agent_name in WORKFLOW_AGENT_NAMES}
    RUN_AGENT_STATUS[run_id] = {agent_name: "idle" for agent_name in WORKFLOW_AGENT_NAMES}
    RUN_FILES[run_id] = []
    RUN_PAUSE_GATES[run_id] = asyncio.Event()
    RUN_PAUSE_GATES[run_id].set()
    RUN_SUBSCRIBERS[run_id] = []
    RUN_RESULTS[run_id] = {
        "run_id": run_id,
        "running": True,
        "paused": False,
        "pause_requested": False,
        "success": False,
        "flag": "",
        "round_index": 0,
    }
    persist_run_state(run_id)


def _ensure_pause_gate(run_id: str) -> asyncio.Event:
    """返回 run 对应的暂停闸门；默认 set 表示允许运行。"""
    gate = RUN_PAUSE_GATES.get(run_id)
    if gate is None:
        gate = asyncio.Event()
        gate.set()
        RUN_PAUSE_GATES[run_id] = gate
    return gate


def request_run_pause(run_id: str) -> None:
    """请求在下一个安全点暂停任务，不会强行打断当前正在执行的 agent。"""
    if not run_id:
        return
    RUN_RESULTS.setdefault(run_id, {})
    RUN_RESULTS[run_id]["pause_requested"] = True
    _ensure_pause_gate(run_id).clear()
    persist_run_state(run_id)


def resume_run(run_id: str) -> bool:
    """恢复一个已暂停或待暂停的任务；返回恢复前是否已处于 paused。"""
    if not run_id:
        return False
    RUN_RESULTS.setdefault(run_id, {})
    was_paused = bool(RUN_RESULTS[run_id].get("paused"))
    RUN_RESULTS[run_id]["pause_requested"] = False
    RUN_RESULTS[run_id]["paused"] = False
    if not RUN_RESULTS[run_id].get("success") and not RUN_RESULTS[run_id].get("cancelled") and not RUN_RESULTS[run_id].get("error"):
        RUN_RESULTS[run_id]["running"] = True
    _ensure_pause_gate(run_id).set()
    persist_run_state(run_id)
    return was_paused


async def wait_if_run_paused() -> None:
    """在安全点检查当前 run 是否应暂停；若已请求暂停，则挂起到恢复。"""
    run_id = CURRENT_RUN_ID.get().strip()
    if not run_id:
        return
    gate = _ensure_pause_gate(run_id)
    if gate.is_set():
        return

    result = RUN_RESULTS.setdefault(run_id, {})
    if not result.get("paused"):
        result["paused"] = True
        result["running"] = False
        emit_workflow_progress("run_paused", data={"status": "paused"})
    await gate.wait()


def set_run_context(run_id: str, round_index: int) -> None:
    """把当前协程绑定到指定 run/轮次，后续 emit_* 和日志写入会自动归属到该 run。"""
    CURRENT_RUN_ID.set(run_id)
    CURRENT_ROUND_INDEX.set(round_index)
    if run_id:
        RUN_RESULTS.setdefault(run_id, {})
        RUN_RESULTS[run_id]["round_index"] = round_index
        persist_run_state(run_id)


def emit_workflow_progress(event_name: str, agent_name: str = "", data: Dict[str, Any] | None = None) -> None:
    """记录一个工作流进度事件，并同步更新节点状态、文件列表、SSE 队列和磁盘快照。"""
    run_id = CURRENT_RUN_ID.get()
    if not run_id:
        # 没有绑定 run_id 时直接跳过 UI 事件链路，不影响主流程执行。
        return

    # event_id 使用 run 内单调递增序号，前端可据此做 after_event_id 增量订阅和去重。
    event = {
        "event_id": len(RUN_EVENTS.get(run_id, [])) + 1,
        "run_id": run_id,
        "round_index": CURRENT_ROUND_INDEX.get(),
        "event_type": "workflow_progress",
        "event_name": event_name,
        "agent_name": agent_name,
        "timestamp": datetime.now().isoformat(),
    }
    if data:
        event["data"] = data

    RUN_EVENTS.setdefault(run_id, []).append(event)

    if event_name == "node_started" and agent_name:
        # 节点开始执行后，把 ReactFlow 对应节点置为 running。
        RUN_AGENT_STATUS.setdefault(run_id, {})[agent_name] = "running"
    elif event_name == "node_completed" and agent_name:
        # 节点完成后写 done/error，前端据此切换节点颜色。
        RUN_AGENT_STATUS.setdefault(run_id, {})[agent_name] = (data or {}).get("status", "done")
    elif event_name == "file_updated" and data:
        file_path = str(data.get("file_path", "")).strip()
        file_kind = str(data.get("file_kind", "")).strip()
        if file_path:
            file_items = RUN_FILES.setdefault(run_id, [])
            # 同一路径只保留最新一条记录，避免文件列表随着多轮更新无限重复增长。
            file_items[:] = [
                item for item in file_items if item.get("file_path") != file_path
            ]
            file_items.append({"file_path": file_path, "file_kind": file_kind})
    elif event_name == "topology_node_created" and data:
        node_file_path = str(data.get("node_file_path", "")).strip()
        if node_file_path:
            file_items = RUN_FILES.setdefault(run_id, [])
            # 新建节点文件也立刻塞进文件列表，前端无需等下一次 file_updated 才能点开。
            file_items[:] = [
                item for item in file_items if item.get("file_path") != node_file_path
            ]
            file_items.append({"file_path": node_file_path, "file_kind": "node"})

    for queue in list(RUN_SUBSCRIBERS.get(run_id, [])):
        try:
            # 对每个 SSE 订阅者做非阻塞推送，避免某个慢客户端拖住后台工作流。
            queue.put_nowait(event)
        except Exception:
            # 队列写失败通常意味着连接已断开，顺手清理无效订阅者。
            RUN_SUBSCRIBERS[run_id].remove(queue)

    persist_run_state(run_id)


def emit_agent_output(agent_name: str, message: str) -> None:
    """记录一条 agent 原始输出日志事件，并推送给前端右侧日志面板。"""
    run_id = CURRENT_RUN_ID.get()
    if not run_id:
        return

    event = {
        "event_id": len(RUN_EVENTS.get(run_id, [])) + 1,
        "run_id": run_id,
        "round_index": CURRENT_ROUND_INDEX.get(),
        "event_type": "agent_output",
        "agent_name": agent_name,
        "timestamp": datetime.now().isoformat(),
        "message": message,
    }

    RUN_EVENTS.setdefault(run_id, []).append(event)
    # agent_outputs 是按 agent_name 分桶的历史日志，前端切换节点时直接取当前桶。
    RUN_AGENT_OUTPUTS.setdefault(run_id, {}).setdefault(agent_name, []).append(
        {
            "event_id": event["event_id"],
            "round_index": event["round_index"],
            "timestamp": event["timestamp"],
            "message": message,
        }
    )

    for queue in list(RUN_SUBSCRIBERS.get(run_id, [])):
        try:
            queue.put_nowait(event)
        except Exception:
            RUN_SUBSCRIBERS[run_id].remove(queue)

    persist_run_state(run_id)


def snapshot_run(run_id: str) -> Dict[str, Any]:
    """返回前端首屏需要的全量快照；后续再由 SSE 基于 last_event_id 接增量事件。"""
    return {
        "run_id": run_id,
        "last_event_id": len(RUN_EVENTS.get(run_id, [])),
        "agent_status": RUN_AGENT_STATUS.get(run_id, {}),
        "agent_outputs": RUN_AGENT_OUTPUTS.get(run_id, {}),
        "files": RUN_FILES.get(run_id, []),
        "result": export_run_result(RUN_RESULTS.get(run_id, {})),
    }


def persist_run_state(run_id: str) -> None:
    """把当前 run 的内存态写到 workspace_dir/run_state.json，支持服务重启后恢复。"""
    workspace_dir = str(RUN_RESULTS.get(run_id, {}).get("workspace_dir", "")).strip()
    if not workspace_dir:
        # 刚 init_run_state() 时 workspace_dir 可能还没写入，直接跳过这次落盘即可。
        return

    state_path = Path(workspace_dir) / RUN_STATE_FILE_NAME
    state_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "events": RUN_EVENTS.get(run_id, []),
        "agent_outputs": RUN_AGENT_OUTPUTS.get(run_id, {}),
        "agent_status": RUN_AGENT_STATUS.get(run_id, {}),
        "files": RUN_FILES.get(run_id, []),
        "result": export_run_result(RUN_RESULTS.get(run_id, {})),
    }
    state_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )


def restore_run_state(run_id: str, workspace_dir: str | Path) -> None:
    """从历史 run_state.json 恢复内存态；快照缺失/损坏时退化成一个已停止的空 run。"""
    workspace_dir = Path(workspace_dir).resolve()
    state_path = workspace_dir / RUN_STATE_FILE_NAME
    if not state_path.exists():
        # 没有快照文件时创建一份空状态，保证 API 仍能返回结构化数据而不是 500。
        init_run_state(run_id)
        RUN_RESULTS[run_id]["workspace_dir"] = str(workspace_dir)
        RUN_RESULTS[run_id]["running"] = False
        RUN_RESULTS[run_id]["paused"] = False
        RUN_RESULTS[run_id]["pause_requested"] = False
        persist_run_state(run_id)
        return

    try:
        payload = json.loads(state_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        # 损坏快照不让服务直接崩，后面所有字段都会继续做类型兜底。
        payload = {}

    # 对每个字段都做类型校验，防止异常 JSON 结构污染全局内存态。
    RUN_EVENTS[run_id] = payload.get("events", []) if isinstance(payload.get("events"), list) else []
    RUN_AGENT_OUTPUTS[run_id] = (
        payload.get("agent_outputs", {})
        if isinstance(payload.get("agent_outputs"), dict)
        else {}
    )
    RUN_AGENT_STATUS[run_id] = (
        payload.get("agent_status", {})
        if isinstance(payload.get("agent_status"), dict)
        else {}
    )
    RUN_FILES[run_id] = (
        payload.get("files", [])
        if isinstance(payload.get("files"), list)
        else []
    )
    RUN_PAUSE_GATES[run_id] = asyncio.Event()
    RUN_PAUSE_GATES[run_id].set()
    result = payload.get("result", {}) if isinstance(payload.get("result"), dict) else {}
    files_dir = str(result.pop("files_dir", "") or result.pop("input_dir", "")).strip()
    status_text = str(result.pop("status", "")).strip()
    if not files_dir:
        files_dir = str((workspace_dir / "files").resolve())
    # 服务重启后历史任务一律视为非 running，避免 UI 误以为后台协程还活着。
    result["running"] = False
    result["paused"] = False
    result["pause_requested"] = False
    RUN_RESULTS[run_id] = {
        "run_id": run_id,
        "running": False,
        "paused": False,
        "pause_requested": False,
        "success": False,
        "flag": "",
        "round_index": 0,
        **result,
        "workspace_dir": str(workspace_dir),
        "files_dir": files_dir,
    }
    if status_text == "success" and not RUN_RESULTS[run_id].get("success"):
        RUN_RESULTS[run_id]["success"] = True
    elif status_text == "failed" and not str(RUN_RESULTS[run_id].get("error", "")).strip():
        RUN_RESULTS[run_id]["error"] = str(result.get("error", "")).strip() or "restored failed task"
    elif (
        status_text == "stopped"
        and not RUN_RESULTS[run_id].get("success")
        and not str(RUN_RESULTS[run_id].get("error", "")).strip()
    ):
        RUN_RESULTS[run_id]["cancelled"] = True
    RUN_SUBSCRIBERS.setdefault(run_id, [])

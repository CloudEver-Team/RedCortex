"""FastAPI Web 服务：负责任务管理 API、后台工作流协程、SSE 事件流和文件预览接口。"""

from __future__ import annotations

import asyncio
import json
import logging
import shutil
import sys
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse

from src.core.orchestrator import SystemOrchestrator
from src.core.arena_profiles import ARENA_NAME_BY_ID, normalize_arena_id
from src.core.project_paths import (
    DEFAULT_RUNTIME_DIR,
    DEFAULT_TASK_DATA_ROOT,
    PROJECT_ROOT as CONFIG_PROJECT_ROOT,
)
from src.core.run_events import (
    CURRENT_RUN_ID,
    RUN_AGENT_OUTPUTS,
    RUN_AGENT_STATUS,
    RUN_EVENTS,
    RUN_FILES,
    RUN_PAUSE_GATES,
    RUN_RESULTS,
    RUN_SUBSCRIBERS,
    emit_workflow_progress,
    init_run_state,
    persist_run_state,
    request_run_pause,
    resume_run,
    restore_run_state,
    set_run_context,
    snapshot_run,
)
from src.core.task_store import delete_task, get_task, list_tasks, upsert_task

app = FastAPI(title="Penetration Workflow UI")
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


<<<<<<< HEAD
def _files_dir_from_record(record: dict) -> str:
    """兼容历史 input_dir 字段，统一返回任务文件目录。"""
    return str(record.get("files_dir") or record.get("input_dir") or "")
=======
def _task_status_from_result(result: dict) -> str:
    """把 RUN_RESULTS 里的布尔状态归一化成前端任务卡片展示用状态字符串。"""
    if result.get("running"):
        return "running"
    if result.get("success"):
        return "success"
    if result.get("cancelled"):
        return "stopped"
    if result.get("error"):
        return "failed"
    return "stopped"
>>>>>>> parent of 7896489 (Merge branch 'main' of https://github.com/Y0uYuGe/tecent_penetration)


def _sync_task_record(task_id: str) -> dict:
    """把 RUN_RESULTS 中的最新任务状态同步到 task_index.json，并返回写回后的任务记录。"""
    result = RUN_RESULTS.get(task_id, {})
    payload = {
        "task_name": str(result.get("task_name") or task_id),
        "target": str(result.get("target", "")),
<<<<<<< HEAD
        "arena": str(result.get("arena", "")),
        "arena_name": str(result.get("arena_name", "")),
        "status": task_status_from_result(result),
=======
        "status": _task_status_from_result(result),
>>>>>>> parent of 7896489 (Merge branch 'main' of https://github.com/Y0uYuGe/tecent_penetration)
        "success": bool(result.get("success")),
        "running": bool(result.get("running")),
        "flag": str(result.get("flag", "")).strip(),
        "round_index": int(result.get("round_index") or 0),
        "error": str(result.get("error", "")),
        "workspace_dir": str(result.get("workspace_dir", "")),
        "files_dir": str(result.get("files_dir", "")),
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
                "arena": str(task.get("arena") or ""),
                "arena_name": str(task.get("arena_name") or ""),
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
            "arena": str(task.get("arena") or ""),
            "arena_name": str(task.get("arena_name") or ""),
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
    RUN_PAUSE_GATES.pop(task_id, None)
    RUN_SUBSCRIBERS.pop(task_id, None)
    RUN_RESULTS.pop(task_id, None)
    RUN_TASKS.pop(task_id, None)


_restore_persisted_tasks()


@app.get("/")
async def index() -> FileResponse:
    """返回主任务看板页面。"""
    return FileResponse(WEB_ROOT / "static" / "task_dashboard.html")


@app.post("/api/tasks")
async def create_task(payload: dict) -> JSONResponse:
    """创建一个新任务 workspace，初始化 run 状态，并异步启动后台工作流。"""
    target = str(payload.get("target", "")).strip()
    if not target:
        raise HTTPException(status_code=400, detail="target 不能为空")
    if Path(target).exists():
        # target 只允许 IP 或 IP:Port，不允许误传本地文件路径。
        raise HTTPException(status_code=400, detail="不支持目标文件路径，请直接传 IP 或 IP:Port")

    task_name = str(payload.get("task_name") or target).strip()
    try:
        arena = normalize_arena_id(payload.get("arena"))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    arena_name = ARENA_NAME_BY_ID[arena]
    run_id = f"task-{datetime.now().strftime('%Y%m%d-%H%M%S')}-{uuid4().hex[:8]}"
    run_workspace_dir = TASK_DATA_ROOT / run_id
    # files/ 是 topology.md 和 node_id.md 的主数据目录；runtime/ 是该任务独立 Claude 沙箱目录。
    run_files_dir = run_workspace_dir / "files"
    run_runtime_dir = run_workspace_dir / "runtime"
    init_run_state(run_id)
    RUN_RESULTS[run_id].update(
        {
            "task_name": task_name,
            "target": target,
            "arena": arena,
            "arena_name": arena_name,
            "workspace_dir": str(run_workspace_dir),
            "files_dir": str(run_files_dir),
            "runtime_dir": str(run_runtime_dir),
            "created_at": datetime.now().isoformat(),
        }
    )
    persist_run_state(run_id)
    _sync_task_record(run_id)

    async def workflow_task() -> None:
        """后台协程主体：持续按轮运行编排器，直到拿到 flag、被取消或异常退出。"""
        round_index = 0
        try:
            orchestrator = SystemOrchestrator(
                files_dir=run_files_dir,
                runtime_dir=run_runtime_dir,
            )
            while True:
                round_index += 1
                # 先绑定 run 上下文，再执行 orchestrator.run()，这样后续日志/事件都会自动归属到该 run。
                set_run_context(run_id, round_index)
                logger.info("workflow_round_started=%s run_id=%s", round_index, run_id)
                if arena == "arena-1":
                    result = await orchestrator.run_arena_1(target)
                elif arena == "arena-2":
                    result = await orchestrator.run_arena_2(target)
                elif arena == "arena-3":
                    result = await orchestrator.run_arena_3(target)
                elif arena == "arena-4":
                    result = await orchestrator.run_arena_4(target)
                else:
                    raise RuntimeError(f"unsupported arena: {arena}")
                RUN_RESULTS[run_id].update(
                    {
                        "task_name": task_name,
                        "target": target,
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
                        "round_index": round_index,
                        "result": result,
                    }
                )
                persist_run_state(run_id)
                _sync_task_record(run_id)
                logger.info(
                    "workflow_round_result=%s run_id=%s result=%s",
                    round_index,
                    run_id,
                    result,
                )
                if result.get("success"):
                    # 只要某轮拿到 flag 就终止后台循环，等待 else 分支统一发 run_finished。
                    break
        except asyncio.CancelledError:
            # stop 接口取消后台协程时，落盘 stopped 状态并通知前端关闭 SSE。
            set_run_context(run_id, max(round_index, 1))
            RUN_RESULTS[run_id].update(
                {
                    "task_name": task_name,
                    "target": target,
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
                    "error": "",
                }
            )
            persist_run_state(run_id)
            _sync_task_record(run_id)
            logger.info("workflow_cancelled run_id=%s", run_id)
            emit_workflow_progress("run_cancelled", data={"status": "stopped"})
        except Exception as exc:
            # 任意异常都写进 RUN_RESULTS.error，前端据此把任务卡片显示成 failed。
            set_run_context(run_id, max(round_index, 1))
            RUN_RESULTS[run_id].update(
                {
                    "task_name": task_name,
                    "target": target,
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
                    "error": repr(exc),
                }
            )
            persist_run_state(run_id)
            _sync_task_record(run_id)
            logger.exception("workflow_failed run_id=%s", run_id)
            emit_workflow_progress("run_failed", data={"error": repr(exc)})
        else:
            # 正常退出说明已拿到 flag，补发终态事件并把 running/cancelled 状态冻结下来。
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

    # 不阻塞 HTTP 请求线程，后台协程句柄留在 RUN_TASKS 里供后续 stop/delete 操作使用。
    RUN_TASKS[run_id] = asyncio.create_task(workflow_task())
    return JSONResponse({"task_id": run_id, "run_id": run_id, "task": get_task(run_id)})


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
    _ensure_task_state(task_id)
    task = RUN_TASKS.get(task_id)
    if task is None or task.done():
        RUN_RESULTS[task_id]["running"] = False
        persist_run_state(task_id)
        return JSONResponse({"task": _sync_task_record(task_id)})

    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    if (
        not RUN_RESULTS.get(task_id, {}).get("cancelled")
        and not RUN_RESULTS.get(task_id, {}).get("success")
        and not RUN_RESULTS.get(task_id, {}).get("error")
    ):
        # 极端情况下后台协程已退出但还没写 cancelled，这里做一次幂等兜底。
        set_run_context(task_id, int(RUN_RESULTS[task_id].get("round_index") or 1))
        RUN_RESULTS[task_id]["cancelled"] = True
        RUN_RESULTS[task_id]["paused"] = False
        RUN_RESULTS[task_id]["pause_requested"] = False
        emit_workflow_progress("run_cancelled", data={"status": "stopped"})
    RUN_RESULTS[task_id]["running"] = False
    RUN_RESULTS[task_id]["paused"] = False
    RUN_RESULTS[task_id]["pause_requested"] = False
    persist_run_state(task_id)
    return JSONResponse({"task": _sync_task_record(task_id)})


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
    # 每个 SSE 连接对应一个 asyncio.Queue，emit_* 时会把新事件 fan-out 到所有订阅队列。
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
            # 客户端主动断开或生成器退出时，清理订阅队列引用，避免 RUN_SUBSCRIBERS 泄漏。
            if queue in RUN_SUBSCRIBERS.get(task_id, []):
                RUN_SUBSCRIBERS[task_id].remove(queue)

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

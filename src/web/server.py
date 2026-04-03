"""FastAPI web UI for the multi-agent workflow."""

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

from src.core.orchestrator import DEFAULT_PROJECT_ROOT, SystemOrchestrator
from src.core.run_events import (
    CURRENT_RUN_ID,
    RUN_AGENT_OUTPUTS,
    RUN_AGENT_STATUS,
    RUN_EVENTS,
    RUN_FILES,
    RUN_RESULTS,
    RUN_SUBSCRIBERS,
    emit_workflow_progress,
    init_run_state,
    persist_run_state,
    restore_run_state,
    set_run_context,
    snapshot_run,
)
from src.core.task_store import delete_task, get_task, list_tasks, upsert_task

app = FastAPI(title="Penetration Workflow UI")
logger = logging.getLogger(__name__)
WEB_ROOT = Path(__file__).resolve().parent
PROJECT_ROOT = DEFAULT_PROJECT_ROOT.resolve()
TASK_DATA_ROOT = PROJECT_ROOT / "data" / "tasks"
RUN_TASKS: dict[str, asyncio.Task] = {}


class TaskAwareFileHandler(logging.Handler):
    """Write each log record to the shared log file and the current task log file."""

    def __init__(self, shared_log_file: Path, task_log_name: str) -> None:
        super().__init__()
        self.shared_log_file = shared_log_file
        self.task_log_name = task_log_name

    @staticmethod
    def _append_log_line(log_file: Path, message: str) -> None:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        with log_file.open("a", encoding="utf-8") as file_obj:
            file_obj.write(message + "\n")

    def emit(self, record: logging.LogRecord) -> None:
        try:
            message = self.format(record)
            self._append_log_line(self.shared_log_file, message)

            run_id = CURRENT_RUN_ID.get().strip()
            workspace_dir = str(RUN_RESULTS.get(run_id, {}).get("workspace_dir", "")).strip()
            if run_id and workspace_dir:
                task_log_file = Path(workspace_dir) / "logs" / self.task_log_name
                self._append_log_line(task_log_file, message)
        except Exception:
            self.handleError(record)

log_dir = PROJECT_ROOT / "logs"
log_dir.mkdir(parents=True, exist_ok=True)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    handlers=[
        TaskAwareFileHandler(log_dir / "system.log", "system.log"),
        logging.StreamHandler(sys.stdout),
    ],
    force=True,
)

agent_output_logger = logging.getLogger("agent_output")
agent_output_logger.handlers.clear()
agent_output_logger.setLevel(logging.INFO)
agent_output_logger.propagate = False
agent_handler = TaskAwareFileHandler(log_dir / "agent_output.log", "agent_output.log")
agent_handler.setFormatter(logging.Formatter("%(asctime)s - %(message)s"))
agent_output_logger.addHandler(agent_handler)


def _task_status_from_result(result: dict) -> str:
    if result.get("running"):
        return "running"
    if result.get("success"):
        return "success"
    if result.get("cancelled"):
        return "stopped"
    if result.get("error"):
        return "failed"
    return "stopped"


def _sync_task_record(task_id: str) -> dict:
    result = RUN_RESULTS.get(task_id, {})
    payload = {
        "task_name": str(result.get("task_name") or task_id),
        "target": str(result.get("target", "")),
        "status": _task_status_from_result(result),
        "success": bool(result.get("success")),
        "running": bool(result.get("running")),
        "flag": str(result.get("flag", "")).strip(),
        "round_index": int(result.get("round_index") or 0),
        "error": str(result.get("error", "")),
        "workspace_dir": str(result.get("workspace_dir", "")),
        "input_dir": str(result.get("input_dir", "")),
        "graph_dir": str(result.get("graph_dir", "")),
        "runtime_dir": str(result.get("runtime_dir", "")),
        "created_at": str(result.get("created_at", "")),
    }
    return upsert_task(task_id, payload)


def _restore_persisted_tasks() -> None:
    for task in list_tasks():
        task_id = str(task.get("task_id", "")).strip()
        workspace_dir = str(task.get("workspace_dir", "")).strip()
        if not task_id or not workspace_dir:
            continue
        restore_run_state(task_id, workspace_dir)
        RUN_RESULTS.setdefault(task_id, {}).update(
            {
                "task_name": str(task.get("task_name") or task_id),
                "target": str(task.get("target", "")),
                "running": False,
                "workspace_dir": workspace_dir,
                "input_dir": str(task.get("input_dir", "")),
                "graph_dir": str(task.get("graph_dir", "")),
                "runtime_dir": str(task.get("runtime_dir", "")),
                "created_at": str(task.get("created_at", "")),
            }
        )
        _sync_task_record(task_id)


def _ensure_task_state(task_id: str) -> None:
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
            "workspace_dir": workspace_dir,
            "input_dir": str(task.get("input_dir", "")),
            "graph_dir": str(task.get("graph_dir", "")),
            "runtime_dir": str(task.get("runtime_dir", "")),
            "created_at": str(task.get("created_at", "")),
        }
    )


def _drop_task_runtime_state(task_id: str) -> None:
    RUN_EVENTS.pop(task_id, None)
    RUN_AGENT_OUTPUTS.pop(task_id, None)
    RUN_AGENT_STATUS.pop(task_id, None)
    RUN_FILES.pop(task_id, None)
    RUN_SUBSCRIBERS.pop(task_id, None)
    RUN_RESULTS.pop(task_id, None)
    RUN_TASKS.pop(task_id, None)


_restore_persisted_tasks()


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(WEB_ROOT / "static" / "task_dashboard.html")


@app.post("/api/tasks")
async def create_task(payload: dict) -> JSONResponse:
    target = str(payload.get("target", "")).strip()
    if not target:
        raise HTTPException(status_code=400, detail="target 不能为空")
    if Path(target).exists():
        raise HTTPException(status_code=400, detail="不支持目标文件路径，请直接传 IP 或 IP:Port")

    task_name = str(payload.get("task_name") or payload.get("name") or target).strip()
    run_id = f"task-{datetime.now().strftime('%Y%m%d-%H%M%S')}-{uuid4().hex[:8]}"
    run_workspace_dir = TASK_DATA_ROOT / run_id
    run_input_dir = run_workspace_dir / "files"
    run_graph_dir = run_workspace_dir / "graphs"
    run_runtime_dir = run_workspace_dir / "runtime"
    init_run_state(run_id)
    RUN_RESULTS[run_id].update(
        {
            "task_name": task_name,
            "target": target,
            "workspace_dir": str(run_workspace_dir),
            "input_dir": str(run_input_dir),
            "graph_dir": str(run_graph_dir),
            "runtime_dir": str(run_runtime_dir),
            "created_at": datetime.now().isoformat(),
        }
    )
    persist_run_state(run_id)
    _sync_task_record(run_id)

    async def workflow_task() -> None:
        round_index = 0
        try:
            orchestrator = SystemOrchestrator(
                input_dir=run_input_dir,
                graph_dir=run_graph_dir,
                runtime_dir=run_runtime_dir,
            )
            while True:
                round_index += 1
                set_run_context(run_id, round_index)
                logger.info("workflow_round_started=%s run_id=%s", round_index, run_id)
                result = await orchestrator.run(target)
                RUN_RESULTS[run_id].update(
                    {
                        "task_name": task_name,
                        "target": target,
                        "workspace_dir": str(run_workspace_dir),
                        "input_dir": str(run_input_dir),
                        "graph_dir": str(run_graph_dir),
                        "runtime_dir": str(run_runtime_dir),
                        "running": not bool(result.get("success")),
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
                    break
        except asyncio.CancelledError:
            set_run_context(run_id, max(round_index, 1))
            RUN_RESULTS[run_id].update(
                {
                    "task_name": task_name,
                    "target": target,
                    "workspace_dir": str(run_workspace_dir),
                    "input_dir": str(run_input_dir),
                    "graph_dir": str(run_graph_dir),
                    "runtime_dir": str(run_runtime_dir),
                    "running": False,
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
            set_run_context(run_id, max(round_index, 1))
            RUN_RESULTS[run_id].update(
                {
                    "task_name": task_name,
                    "target": target,
                    "workspace_dir": str(run_workspace_dir),
                    "input_dir": str(run_input_dir),
                    "graph_dir": str(run_graph_dir),
                    "runtime_dir": str(run_runtime_dir),
                    "running": False,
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
            set_run_context(run_id, max(round_index, 1))
            RUN_RESULTS[run_id]["running"] = False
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

    RUN_TASKS[run_id] = asyncio.create_task(workflow_task())
    return JSONResponse({"task_id": run_id, "run_id": run_id, "task": get_task(run_id)})


@app.post("/api/runs")
async def create_run(payload: dict) -> JSONResponse:
    return await create_task(payload)


@app.get("/api/tasks")
async def get_tasks() -> JSONResponse:
    for task_id in list(RUN_RESULTS.keys()):
        _sync_task_record(task_id)
    return JSONResponse({"tasks": list_tasks()})


@app.get("/api/tasks/{task_id}")
async def get_task_detail(task_id: str) -> JSONResponse:
    _ensure_task_state(task_id)
    return JSONResponse({"task": _sync_task_record(task_id)})


@app.post("/api/tasks/{task_id}/stop")
async def stop_task(task_id: str) -> JSONResponse:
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
        set_run_context(task_id, int(RUN_RESULTS[task_id].get("round_index") or 1))
        RUN_RESULTS[task_id]["cancelled"] = True
        emit_workflow_progress("run_cancelled", data={"status": "stopped"})
    RUN_RESULTS[task_id]["running"] = False
    persist_run_state(task_id)
    return JSONResponse({"task": _sync_task_record(task_id)})


@app.delete("/api/tasks/{task_id}")
async def remove_task(task_id: str) -> JSONResponse:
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


@app.get("/api/runs/{run_id}/snapshot")
async def get_run_snapshot(run_id: str) -> JSONResponse:
    _ensure_task_state(run_id)
    return JSONResponse(snapshot_run(run_id))


@app.get("/api/tasks/{task_id}/snapshot")
async def get_task_snapshot(task_id: str) -> JSONResponse:
    return await get_run_snapshot(task_id)


@app.get("/api/runs/{run_id}/events")
async def stream_run_events(
    run_id: str,
    after_event_id: int = Query(0, ge=0),
) -> StreamingResponse:
    _ensure_task_state(run_id)

    queue: asyncio.Queue = asyncio.Queue()
    RUN_SUBSCRIBERS.setdefault(run_id, []).append(queue)

    async def event_stream():
        seen_event_ids = set()
        try:
            for event in RUN_EVENTS.get(run_id, []):
                event_id = int(event.get("event_id") or 0)
                if event_id <= after_event_id:
                    continue
                seen_event_ids.add(event_id)
                yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"

            if not RUN_RESULTS.get(run_id, {}).get("running", False):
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
                    return
        finally:
            if queue in RUN_SUBSCRIBERS.get(run_id, []):
                RUN_SUBSCRIBERS[run_id].remove(queue)

    return StreamingResponse(event_stream(), media_type="text/event-stream")


@app.get("/api/tasks/{task_id}/events")
async def stream_task_events(
    task_id: str,
    after_event_id: int = Query(0, ge=0),
) -> StreamingResponse:
    return await stream_run_events(task_id, after_event_id=after_event_id)


@app.get("/api/files")
async def read_project_file(path: str = Query(...)) -> JSONResponse:
    file_path = Path(path).resolve()
    if PROJECT_ROOT not in file_path.parents and file_path != PROJECT_ROOT:
        raise HTTPException(status_code=400, detail="只能读取当前项目内文件")
    if not file_path.exists() or not file_path.is_file():
        raise HTTPException(status_code=404, detail="文件不存在")
    return JSONResponse(
        {
            "file_path": str(file_path),
            "content": file_path.read_text(encoding="utf-8"),
        }
    )

"""FastAPI web UI for the multi-agent workflow."""

from __future__ import annotations

import asyncio
import json
import logging
import sys
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse

from src.core.orchestrator import DEFAULT_INPUT_DIR, DEFAULT_PROJECT_ROOT, SystemOrchestrator
from src.core.run_events import (
    RUN_EVENTS,
    RUN_RESULTS,
    RUN_SUBSCRIBERS,
    emit_workflow_progress,
    init_run_state,
    set_run_context,
    snapshot_run,
)

app = FastAPI(title="Penetration Workflow UI")
logger = logging.getLogger(__name__)
WEB_ROOT = Path(__file__).resolve().parent
PROJECT_ROOT = DEFAULT_PROJECT_ROOT.resolve()
RUN_TASKS: dict[str, asyncio.Task] = {}

log_dir = PROJECT_ROOT / "logs"
log_dir.mkdir(parents=True, exist_ok=True)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    handlers=[
        logging.FileHandler(log_dir / "system.log", encoding="utf-8"),
        logging.StreamHandler(sys.stdout),
    ],
    force=True,
)

agent_output_logger = logging.getLogger("agent_output")
agent_output_logger.handlers.clear()
agent_output_logger.setLevel(logging.INFO)
agent_output_logger.propagate = False
agent_handler = logging.FileHandler(log_dir / "agent_output.log", encoding="utf-8")
agent_handler.setFormatter(logging.Formatter("%(asctime)s - %(message)s"))
agent_output_logger.addHandler(agent_handler)


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(WEB_ROOT / "static" / "index.html")


@app.post("/api/runs")
async def create_run(payload: dict) -> JSONResponse:
    if any(result.get("running") for result in RUN_RESULTS.values()):
        raise HTTPException(status_code=409, detail="已有工作流正在运行")

    target = str(payload.get("target", "")).strip()
    if not target:
        raise HTTPException(status_code=400, detail="target 不能为空")
    if Path(target).exists():
        raise HTTPException(status_code=400, detail="不支持目标文件路径，请直接传 IP 或 IP:Port")

    run_id = f"run-{datetime.now().strftime('%Y%m%d-%H%M%S')}-{uuid4().hex[:8]}"
    init_run_state(run_id)

    async def workflow_task() -> None:
        orchestrator = SystemOrchestrator(input_dir=DEFAULT_INPUT_DIR)
        round_index = 0
        try:
            while True:
                round_index += 1
                set_run_context(run_id, round_index)
                logger.info("workflow_round_started=%s run_id=%s", round_index, run_id)
                result = await orchestrator.run(target)
                RUN_RESULTS[run_id].update(
                    {
                        "running": not bool(result.get("success")),
                        "success": bool(result.get("success")),
                        "flag": str(result.get("flag", "")).strip(),
                        "round_index": round_index,
                        "result": result,
                    }
                )
                logger.info(
                    "workflow_round_result=%s run_id=%s result=%s",
                    round_index,
                    run_id,
                    result,
                )
                if result.get("success"):
                    break
        except Exception as exc:
            set_run_context(run_id, max(round_index, 1))
            RUN_RESULTS[run_id].update(
                {
                    "running": False,
                    "success": False,
                    "flag": "",
                    "round_index": max(round_index, 1),
                    "error": repr(exc),
                }
            )
            logger.exception("workflow_failed run_id=%s", run_id)
            emit_workflow_progress("run_failed", data={"error": repr(exc)})
        else:
            set_run_context(run_id, max(round_index, 1))
            RUN_RESULTS[run_id]["running"] = False
            emit_workflow_progress(
                "run_finished",
                data={
                    "success": True,
                    "flag": str(RUN_RESULTS[run_id].get("flag", "")).strip(),
                },
            )

    RUN_TASKS[run_id] = asyncio.create_task(workflow_task())
    return JSONResponse({"run_id": run_id})


@app.get("/api/runs/{run_id}/snapshot")
async def get_run_snapshot(run_id: str) -> JSONResponse:
    if run_id not in RUN_RESULTS:
        raise HTTPException(status_code=404, detail="run_id 不存在")
    return JSONResponse(snapshot_run(run_id))


@app.get("/api/runs/{run_id}/events")
async def stream_run_events(run_id: str) -> StreamingResponse:
    if run_id not in RUN_RESULTS:
        raise HTTPException(status_code=404, detail="run_id 不存在")

    queue: asyncio.Queue = asyncio.Queue()
    RUN_SUBSCRIBERS.setdefault(run_id, []).append(queue)

    async def event_stream():
        seen_event_ids = set()
        try:
            for event in RUN_EVENTS.get(run_id, []):
                seen_event_ids.add(event.get("event_id"))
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
                    and event.get("event_name") in {"run_finished", "run_failed"}
                ):
                    return
        finally:
            if queue in RUN_SUBSCRIBERS.get(run_id, []):
                RUN_SUBSCRIBERS[run_id].remove(queue)

    return StreamingResponse(event_stream(), media_type="text/event-stream")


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

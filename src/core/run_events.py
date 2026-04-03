"""Global workflow event state for the web UI."""

from __future__ import annotations

import asyncio
import json
from contextvars import ContextVar
from datetime import datetime
from pathlib import Path
from typing import Any, Dict

CURRENT_RUN_ID: ContextVar[str] = ContextVar("CURRENT_RUN_ID", default="")
CURRENT_ROUND_INDEX: ContextVar[int] = ContextVar("CURRENT_ROUND_INDEX", default=0)

RUN_EVENTS: Dict[str, list[Dict[str, Any]]] = {}
RUN_AGENT_OUTPUTS: Dict[str, Dict[str, list[Dict[str, Any]]]] = {}
RUN_AGENT_STATUS: Dict[str, Dict[str, str]] = {}
RUN_FILES: Dict[str, list[Dict[str, str]]] = {}
RUN_SUBSCRIBERS: Dict[str, list[asyncio.Queue]] = {}
RUN_RESULTS: Dict[str, Dict[str, Any]] = {}
RUN_STATE_FILE_NAME = "run_state.json"

WORKFLOW_AGENT_NAMES = [
    "information-gathering-main",
    "IG-01-asset-recon-discovery",
    "IG-02-traffic-protocol-analysis",
    "IG-03-log-forensics-hunting",
    "IG-04-config-baseline-audit",
    "IG-05-threat-modeling-intel",
    "path-planner",
    "exploitation-main",
    "EX-01-web-api-exploitation",
    "EX-02-authz-session-bypass",
    "EX-03-cloud-container-exploitation",
    "EX-04-ad-lateral-privesc",
    "EX-05-redteam-initialaccess-c2",
    "context-summarizer",
]


def init_run_state(run_id: str) -> None:
    RUN_EVENTS[run_id] = []
    RUN_AGENT_OUTPUTS[run_id] = {agent_name: [] for agent_name in WORKFLOW_AGENT_NAMES}
    RUN_AGENT_STATUS[run_id] = {agent_name: "idle" for agent_name in WORKFLOW_AGENT_NAMES}
    RUN_FILES[run_id] = []
    RUN_SUBSCRIBERS[run_id] = []
    RUN_RESULTS[run_id] = {
        "run_id": run_id,
        "running": True,
        "success": False,
        "flag": "",
        "round_index": 0,
    }
    persist_run_state(run_id)


def set_run_context(run_id: str, round_index: int) -> None:
    CURRENT_RUN_ID.set(run_id)
    CURRENT_ROUND_INDEX.set(round_index)
    if run_id:
        RUN_RESULTS.setdefault(run_id, {})
        RUN_RESULTS[run_id]["round_index"] = round_index
        persist_run_state(run_id)


def emit_workflow_progress(event_name: str, agent_name: str = "", data: Dict[str, Any] | None = None) -> None:
    run_id = CURRENT_RUN_ID.get()
    if not run_id:
        return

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
        RUN_AGENT_STATUS.setdefault(run_id, {})[agent_name] = "running"
    elif event_name == "node_completed" and agent_name:
        RUN_AGENT_STATUS.setdefault(run_id, {})[agent_name] = (data or {}).get("status", "done")
    elif event_name == "file_updated" and data:
        file_path = str(data.get("file_path", "")).strip()
        file_kind = str(data.get("file_kind", "")).strip()
        if file_path:
            file_items = RUN_FILES.setdefault(run_id, [])
            file_items[:] = [
                item for item in file_items if item.get("file_path") != file_path
            ]
            file_items.append({"file_path": file_path, "file_kind": file_kind})
    elif event_name == "topology_node_created" and data:
        node_file_path = str(data.get("node_file_path", "")).strip()
        if node_file_path:
            file_items = RUN_FILES.setdefault(run_id, [])
            file_items[:] = [
                item for item in file_items if item.get("file_path") != node_file_path
            ]
            file_items.append({"file_path": node_file_path, "file_kind": "node"})

    for queue in list(RUN_SUBSCRIBERS.get(run_id, [])):
        try:
            queue.put_nowait(event)
        except Exception:
            RUN_SUBSCRIBERS[run_id].remove(queue)

    persist_run_state(run_id)


def emit_agent_output(agent_name: str, message: str) -> None:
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
    RUN_AGENT_OUTPUTS.setdefault(run_id, {}).setdefault(agent_name, []).append(
        {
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
    return {
        "run_id": run_id,
        "last_event_id": len(RUN_EVENTS.get(run_id, [])),
        "agent_status": RUN_AGENT_STATUS.get(run_id, {}),
        "agent_outputs": RUN_AGENT_OUTPUTS.get(run_id, {}),
        "files": RUN_FILES.get(run_id, []),
        "result": RUN_RESULTS.get(run_id, {}),
    }


def persist_run_state(run_id: str) -> None:
    workspace_dir = str(RUN_RESULTS.get(run_id, {}).get("workspace_dir", "")).strip()
    if not workspace_dir:
        return

    state_path = Path(workspace_dir) / RUN_STATE_FILE_NAME
    state_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "events": RUN_EVENTS.get(run_id, []),
        "agent_outputs": RUN_AGENT_OUTPUTS.get(run_id, {}),
        "agent_status": RUN_AGENT_STATUS.get(run_id, {}),
        "files": RUN_FILES.get(run_id, []),
        "result": RUN_RESULTS.get(run_id, {}),
    }
    state_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )


def restore_run_state(run_id: str, workspace_dir: str | Path) -> None:
    workspace_dir = Path(workspace_dir).resolve()
    state_path = workspace_dir / RUN_STATE_FILE_NAME
    if not state_path.exists():
        init_run_state(run_id)
        RUN_RESULTS[run_id]["workspace_dir"] = str(workspace_dir)
        RUN_RESULTS[run_id]["running"] = False
        persist_run_state(run_id)
        return

    try:
        payload = json.loads(state_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        payload = {}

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
    result = payload.get("result", {}) if isinstance(payload.get("result"), dict) else {}
    result["running"] = False
    RUN_RESULTS[run_id] = {
        "run_id": run_id,
        "running": False,
        "success": False,
        "flag": "",
        "round_index": 0,
        **result,
        "workspace_dir": str(workspace_dir),
    }
    RUN_SUBSCRIBERS.setdefault(run_id, [])

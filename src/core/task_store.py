"""Task metadata persistence for the web UI."""

from __future__ import annotations

import json
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

PROJECT_ROOT = Path("/opt/tecent_penetration_simple")
TASK_DATA_ROOT = PROJECT_ROOT / "data" / "tasks"
TASK_INDEX_FILE = TASK_DATA_ROOT / "task_index.json"

_TASK_STORE_LOCK = threading.Lock()


def _read_task_index() -> Dict[str, Dict[str, Any]]:
    if not TASK_INDEX_FILE.exists():
        return {}
    try:
        data = json.loads(TASK_INDEX_FILE.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def _write_task_index(task_index: Dict[str, Dict[str, Any]]) -> None:
    TASK_DATA_ROOT.mkdir(parents=True, exist_ok=True)
    TASK_INDEX_FILE.write_text(
        json.dumps(task_index, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def upsert_task(task_id: str, task_payload: Dict[str, Any]) -> Dict[str, Any]:
    task_id = task_id.strip()
    if not task_id:
        raise ValueError("task_id is empty")

    with _TASK_STORE_LOCK:
        task_index = _read_task_index()
        current = task_index.get(task_id, {})
        now_text = datetime.now().isoformat()
        task_record = {
            **current,
            **task_payload,
            "task_id": task_id,
            "updated_at": now_text,
            "created_at": str(
                task_payload.get("created_at")
                or current.get("created_at")
                or now_text
            ),
        }
        task_index[task_id] = task_record
        _write_task_index(task_index)
        return task_record


def get_task(task_id: str) -> Dict[str, Any]:
    with _TASK_STORE_LOCK:
        return dict(_read_task_index().get(task_id, {}))


def list_tasks() -> List[Dict[str, Any]]:
    with _TASK_STORE_LOCK:
        tasks = [dict(item) for item in _read_task_index().values()]
    tasks.sort(key=lambda item: str(item.get("created_at", "")), reverse=True)
    return tasks


def delete_task(task_id: str) -> None:
    task_id = task_id.strip()
    if not task_id:
        raise ValueError("task_id is empty")

    with _TASK_STORE_LOCK:
        task_index = _read_task_index()
        task_index.pop(task_id, None)
        _write_task_index(task_index)

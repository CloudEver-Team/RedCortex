"""Web 任务元数据索引读写工具：维护 data/tasks/task_index.json。"""

from __future__ import annotations

import json
import os
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

from src.core.project_paths import DEFAULT_TASK_DATA_ROOT

TASK_DATA_ROOT = DEFAULT_TASK_DATA_ROOT
TASK_INDEX_FILE = TASK_DATA_ROOT / "task_index.json"

# task_index.json 是共享文件，所有读写都用进程内锁串行化，避免并发请求互相覆盖。
_TASK_STORE_LOCK = threading.Lock()


def _read_task_index() -> Dict[str, Dict[str, Any]]:
    """读取完整任务索引；文件不存在或 JSON 损坏时返回空字典兜底。"""
    if not TASK_INDEX_FILE.exists():
        return {}
    try:
        data = json.loads(TASK_INDEX_FILE.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def _write_task_index(task_index: Dict[str, Dict[str, Any]]) -> None:
    """把完整任务索引原子式重写回磁盘，目录缺失时先创建父目录。"""
    TASK_DATA_ROOT.mkdir(parents=True, exist_ok=True)
    _atomic_write_text(
        TASK_INDEX_FILE,
        json.dumps(task_index, ensure_ascii=False, indent=2),
    )


def _atomic_write_text(target_path: Path, content: str) -> None:
    """原子式覆盖文本文件，避免并发读取时读到半截 JSON。"""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target_path.with_name(f".{target_path.name}.tmp-{os.getpid()}-{threading.get_ident()}")
    try:
        tmp_path.write_text(content, encoding="utf-8")
        os.replace(tmp_path, target_path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


def upsert_task(task_id: str, task_payload: Dict[str, Any]) -> Dict[str, Any]:
    """新增或更新单个任务记录，并自动刷新 created_at/updated_at 元数据。"""
    task_id = task_id.strip()
    if not task_id:
        raise ValueError("task_id is empty")

    with _TASK_STORE_LOCK:
        task_index = _read_task_index()
        current = task_index.get(task_id, {})
        # 兼容旧版本残留字段：graphs/ 目录已经删除，这里顺手清理老元数据。
        current.pop("graph_dir", None)
        current_files_dir = str(current.get("files_dir") or current.get("input_dir") or "").strip()
        payload_files_dir = str(task_payload.get("files_dir") or task_payload.get("input_dir") or "").strip()
        now_text = datetime.now().isoformat()
        # 保留旧字段，再用本次 payload 覆盖；created_at 优先沿用原记录，避免每次更新都重置创建时间。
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
        if payload_files_dir or current_files_dir:
            task_record["files_dir"] = payload_files_dir or current_files_dir
        # 清理旧版本残留字段，避免已废弃元数据重新写回索引。
        task_record.pop("graph_dir", None)
        task_record.pop("input_dir", None)
        task_index[task_id] = task_record
        _write_task_index(task_index)
        return task_record


def get_task(task_id: str) -> Dict[str, Any]:
    """按 task_id 查询单条任务记录；返回副本避免外部直接改内部 dict。"""
    with _TASK_STORE_LOCK:
        return dict(_read_task_index().get(task_id, {}))


def list_tasks() -> List[Dict[str, Any]]:
    """返回所有任务记录，并按创建时间倒序排列，方便 UI 左侧列表优先显示新任务。"""
    with _TASK_STORE_LOCK:
        tasks = [dict(item) for item in _read_task_index().values()]
    tasks.sort(key=lambda item: str(item.get("created_at", "")), reverse=True)
    return tasks


def delete_task(task_id: str) -> None:
    """从 task_index.json 里移除任务元数据；任务目录本身由 server.py 负责删除。"""
    task_id = task_id.strip()
    if not task_id:
        raise ValueError("task_id is empty")

    with _TASK_STORE_LOCK:
        task_index = _read_task_index()
        task_index.pop(task_id, None)
        _write_task_index(task_index)

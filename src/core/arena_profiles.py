"""赛区元数据：定义可选赛区及其显示名称。"""

from __future__ import annotations

from typing import Any

ARENA_OPTIONS = [
    {"id": "arena-1", "name": "第一赛区 · 识器·明理"},
    {"id": "arena-2", "name": "第二赛区 · 洞见·虚实"},
    {"id": "arena-3", "name": "第三赛区 · 执刃·循迹"},
    {"id": "arena-4", "name": "第四赛区 · 铸剑·止戈"},
]

ARENA_NAME_BY_ID = {item["id"]: item["name"] for item in ARENA_OPTIONS}
DEFAULT_ARENA_ID = ARENA_OPTIONS[0]["id"]


def normalize_arena_id(value: Any) -> str:
    """把输入规范成合法赛区 id；空值回退默认赛区，未知值直接报错。"""
    arena_id = str(value or "").strip() or DEFAULT_ARENA_ID
    if arena_id not in ARENA_NAME_BY_ID:
        raise ValueError(f"未知赛区: {arena_id}")
    return arena_id

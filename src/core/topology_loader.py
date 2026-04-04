"""轻量文件读取封装：统一按 UTF-8 读取 topology.md 和节点 Markdown。"""

from __future__ import annotations

from pathlib import Path


def read_text_file(filepath: str | Path) -> str:
    """读取指定文本文件内容；路径参数既支持字符串也支持 Path。"""
    path = Path(filepath)
    return path.read_text(encoding="utf-8")

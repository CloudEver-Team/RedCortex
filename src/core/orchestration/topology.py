"""轻量文件读取封装：统一按 UTF-8 读取 topology.md 和 nodes/*.md。"""

from __future__ import annotations

from pathlib import Path


def _resolve_path(filepath: str | Path) -> Path:
    return Path(filepath).resolve()


def read_text_file(filepath: str | Path) -> str:
    """读取指定文本文件内容；路径参数既支持字符串也支持 Path。"""
    path = _resolve_path(filepath)
    return path.read_text(encoding="utf-8")


def build_analysis_context(files_dir: str | Path, topology_file: str | Path) -> str:
    """拼出供 agent 使用的完整上下文：topology.md + nodes/*.md。"""
    files_root = _resolve_path(files_dir)
    topology_path = _resolve_path(topology_file)
    nodes_root = files_root / "nodes"

    sections = [
        "[topology.md]",
        read_text_file(topology_path).strip(),
    ]
    for node_file in sorted(nodes_root.glob("*.md")):
        sections.extend(
            [
                f"[node file: nodes/{node_file.name}]",
                read_text_file(node_file).strip(),
            ]
        )
    return "\n\n".join(section for section in sections if section)

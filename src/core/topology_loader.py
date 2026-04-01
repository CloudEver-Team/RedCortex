"""Helpers for reading Markdown topology and node files."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, List, Sequence


def read_text_file(filepath: str | Path) -> str:
    path = Path(filepath)
    if not path.exists():
        return ""
    return path.read_text(encoding="utf-8")


def extract_markdown_field(text: str, *labels: str) -> str:
    for label in labels:
        pattern = re.compile(
            rf"^\s*[-*]?\s*(?:\*\*)?{re.escape(label)}(?:\*\*)?\s*[:：]\s*(.+?)\s*$",
            re.IGNORECASE | re.MULTILINE,
        )
        match = pattern.search(text)
        if match:
            return match.group(1).strip()
    return ""


def extract_markdown_section(text: str, *headings: str) -> str:
    if not headings:
        return ""

    heading_pattern = "|".join(re.escape(heading) for heading in headings)
    pattern = re.compile(
        rf"(?ims)^\s{{0,3}}#+\s*(?:{heading_pattern})\s*$\n(.*?)(?=^\s{{0,3}}#|\Z)"
    )
    match = pattern.search(text)
    if not match:
        return ""
    return match.group(1).strip()


def extract_markdown_list(
    text: str,
    *,
    headings: Sequence[str] = (),
    labels: Sequence[str] = (),
) -> List[str]:
    values: List[str] = []

    if headings:
        section = extract_markdown_section(text, *headings)
        if section:
            for line in section.splitlines():
                bullet_match = re.match(r"^\s*[-*]\s+(.+?)\s*$", line)
                if bullet_match:
                    values.append(bullet_match.group(1).strip())

    if not values:
        for label in labels:
            inline_value = extract_markdown_field(text, label)
            if inline_value:
                values.extend(
                    part.strip()
                    for part in re.split(r"[;,，]", inline_value)
                    if part.strip()
                )

    deduped: List[str] = []
    seen = set()
    for value in values:
        if value and value not in seen:
            seen.add(value)
            deduped.append(value)
    return deduped


def parse_float_field(text: str, *labels: str, default: float = 0.0) -> float:
    raw = extract_markdown_field(text, *labels)
    try:
        return float(raw)
    except (TypeError, ValueError):
        return default


def parse_node_markdown(text: str, *, node_id: str) -> Dict[str, Any]:
    data: Dict[str, Any] = {
        "node_id": extract_markdown_field(text, "node_id", "node id", "节点ID") or node_id,
        "title": extract_markdown_field(text, "title", "标题"),
        "hostname": extract_markdown_field(text, "hostname", "主机名"),
        "role": extract_markdown_field(text, "role", "角色"),
        "ip_address": extract_markdown_field(text, "ip_address", "ip", "IP"),
        "operating_system": extract_markdown_field(text, "operating_system", "os", "操作系统"),
        "product": extract_markdown_field(text, "product", "产品"),
        "platform": extract_markdown_field(text, "platform", "平台"),
        "framework": extract_markdown_field(text, "framework", "框架"),
        "exposure": extract_markdown_field(text, "exposure", "暴露面"),
        "product_scene": extract_markdown_field(text, "product_scene", "product scene", "产品场景"),
        "goal": extract_markdown_field(text, "goal", "目标"),
        "segment": extract_markdown_field(text, "segment", "网段", "区域"),
        "notes": extract_markdown_section(text, "Notes", "备注", "说明")
        or extract_markdown_field(text, "notes", "备注"),
        "priority": parse_float_field(text, "priority", "优先级", default=0.0),
    }

    data["feature_points"] = extract_markdown_list(
        text,
        headings=("Feature Points", "功能点", "Features"),
        labels=("feature_points", "功能点"),
    )
    data["open_services"] = extract_markdown_list(
        text,
        headings=("Open Services", "开放服务", "Services"),
        labels=("open_services", "开放服务"),
    )
    data["artifacts"] = extract_markdown_list(
        text,
        headings=("Artifacts", "证据", "Artifacts / Evidence"),
        labels=("artifacts", "证据"),
    )

    metadata = {
        key: data[key]
        for key in ("priority", "goal", "product", "platform", "framework", "exposure", "product_scene", "segment")
        if data.get(key) not in ("", None)
    }
    data["metadata"] = metadata
    return data


def parse_memory_markdown(text: str) -> Dict[str, Any]:
    return {
        "summary": extract_markdown_section(text, "Summary", "摘要")
        or extract_markdown_field(text, "summary", "摘要"),
        "carry_over": extract_markdown_list(
            text,
            headings=("Carry Over", "保留信息"),
            labels=("carry_over", "保留信息"),
        ),
        "avoid_repetition": extract_markdown_list(
            text,
            headings=("Avoid Repetition", "不要重复"),
            labels=("avoid_repetition", "不要重复"),
        ),
    }


def load_topology_bundle(filepath: str) -> Dict[str, Any]:
    path = Path(filepath).resolve()
    topology_text = read_text_file(path)
    return {
        "path": str(path),
        "text": topology_text,
        "nodes": [],
    }

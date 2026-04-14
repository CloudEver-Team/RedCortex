"""Workflow profile metadata and legacy arena compatibility helpers."""

from __future__ import annotations

from typing import Any

WORKFLOW_OPTIONS = [
    {
        "id": "layered-capability-multi-agent",
        "name": "分层能力多Agent工作流",
        "description": "1 个总控 agent + 4 个通用能力 agent + 10+ 个领域专家 agent + 1 个证据裁判/写作收口链路。",
    },
]

WORKFLOW_NAME_BY_ID = {item["id"]: item["name"] for item in WORKFLOW_OPTIONS}
DEFAULT_WORKFLOW_ID = WORKFLOW_OPTIONS[0]["id"]

LEGACY_WORKFLOW_ALIASES = {
    "classic-multi-agent": DEFAULT_WORKFLOW_ID,
    "compact-dual-agent": DEFAULT_WORKFLOW_ID,
    "unified": DEFAULT_WORKFLOW_ID,
}


def normalize_workflow_id(value: Any) -> str:
    """Normalize incoming workflow ids and accept legacy arena ids as aliases."""
    workflow_id = str(value or "").strip() or DEFAULT_WORKFLOW_ID
    workflow_id = LEGACY_WORKFLOW_ALIASES.get(workflow_id, workflow_id)
    if workflow_id not in WORKFLOW_NAME_BY_ID:
        raise ValueError(f"未知工作流: {workflow_id}")
    return workflow_id


def resolve_workflow_id(
    workflow: Any = "",
    *,
    arena: Any = "",
    default: str = DEFAULT_WORKFLOW_ID,
) -> str:
    """Resolve workflow id from workflow field first, then fall back to legacy arena."""
    for candidate in (workflow, arena):
        text = str(candidate or "").strip()
        if not text:
            continue
        mapped = LEGACY_WORKFLOW_ALIASES.get(text, text)
        if mapped in WORKFLOW_NAME_BY_ID:
            return mapped
    return default


def get_workflow_name(
    workflow: Any = "",
    *,
    arena: Any = "",
    default: str = DEFAULT_WORKFLOW_ID,
) -> str:
    """Return the display name for workflow id or legacy arena value."""
    workflow_id = resolve_workflow_id(workflow, arena=arena, default=default)
    return WORKFLOW_NAME_BY_ID.get(workflow_id, workflow_id)

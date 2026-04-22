"""Workflow profile metadata for the active multi-agent workflow."""

from __future__ import annotations

from typing import Any

DEFAULT_WORKFLOW_ID = "layered-capability-multi-agent"
DEFAULT_WORKFLOW_NAME = "分层能力多Agent工作流"
WORKFLOW_NAME_BY_ID = {DEFAULT_WORKFLOW_ID: DEFAULT_WORKFLOW_NAME}


def normalize_workflow_id(value: Any) -> str:
    """Normalize incoming workflow ids for task creation."""
    workflow_id = str(value or "").strip() or DEFAULT_WORKFLOW_ID
    if workflow_id not in WORKFLOW_NAME_BY_ID:
        raise ValueError(f"未知工作流: {workflow_id}")
    return workflow_id


def resolve_workflow_id(
    workflow: Any = "",
    *,
    default: str = DEFAULT_WORKFLOW_ID,
) -> str:
    """Resolve stored workflow ids for display; unknown values fall back to default."""
    workflow_id = str(workflow or "").strip()
    if workflow_id in WORKFLOW_NAME_BY_ID:
        return workflow_id
    return default


def get_workflow_name(
    workflow: Any = "",
    *,
    default: str = DEFAULT_WORKFLOW_ID,
) -> str:
    """Return the display name for a workflow id."""
    workflow_id = resolve_workflow_id(workflow, default=default)
    return WORKFLOW_NAME_BY_ID.get(workflow_id, workflow_id)

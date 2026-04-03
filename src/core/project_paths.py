"""Shared project path discovery helpers."""

from __future__ import annotations

import os
from pathlib import Path

PROJECT_ROOT_ENV = "TECENT_PENETRATION_SIMPLE_ROOT"


def resolve_project_root() -> Path:
    """Resolve the repository root without hardcoding an absolute /opt path."""
    root_override = os.getenv(PROJECT_ROOT_ENV, "").strip()
    if root_override:
        return Path(root_override).expanduser().resolve()
    return Path(__file__).resolve().parents[2]


PROJECT_ROOT = resolve_project_root()
LEGACY_PROJECT_ROOT = PROJECT_ROOT.parent / "tecent_penetration"
DEFAULT_INPUT_DIR = PROJECT_ROOT / "src" / "file"
DEFAULT_GRAPH_DIR = PROJECT_ROOT / "data" / "graphs"
DEFAULT_RUNTIME_DIR = PROJECT_ROOT / "runtime"
DEFAULT_TASK_DATA_ROOT = PROJECT_ROOT / "data" / "tasks"

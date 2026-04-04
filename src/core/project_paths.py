"""项目路径发现与默认目录常量，供 CLI/Web/编排器统一复用。"""

from __future__ import annotations

import os
from pathlib import Path

PROJECT_ROOT_ENV = "TECENT_PENETRATION_SIMPLE_ROOT"


def resolve_project_root() -> Path:
    """解析仓库根目录：优先用环境变量覆盖，否则按当前文件位置回推。"""
    root_override = os.getenv(PROJECT_ROOT_ENV, "").strip()
    if root_override:
        return Path(root_override).expanduser().resolve()
    return Path(__file__).resolve().parents[2]


# PROJECT_ROOT 是所有默认目录的基准目录；旧仓库路径只用于兼容读取老 .env。
PROJECT_ROOT = resolve_project_root()
LEGACY_PROJECT_ROOT = PROJECT_ROOT.parent / "tecent_penetration"
DEFAULT_INPUT_DIR = PROJECT_ROOT / "src" / "file"
DEFAULT_RUNTIME_DIR = PROJECT_ROOT / "runtime"
DEFAULT_TASK_DATA_ROOT = PROJECT_ROOT / "data" / "tasks"

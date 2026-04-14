"""项目路径发现与默认目录常量，供 Web/编排器统一复用。"""

from __future__ import annotations

from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_RUNTIME_DIR = PROJECT_ROOT / "runtime"
DEFAULT_TASK_DATA_ROOT = PROJECT_ROOT / "data" / "tasks"
DEFAULT_KNOWLEDGE_ROOT = PROJECT_ROOT / "knowledge"
DEFAULT_AGENT_SKILLS_ROOT = PROJECT_ROOT / "agent-skills"
DEFAULT_PAYLOADS_ALL_THE_THINGS_ROOT = PROJECT_ROOT / "其他项目" / "LuaN1aoAgent" / "knowledge_base" / "PayloadsAllTheThings"

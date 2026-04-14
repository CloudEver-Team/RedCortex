"""Shared helpers for the local sandbox MCP service and the injected toolset module."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from src.core.project_paths import PROJECT_ROOT

SANDBOX_DATA_ROOT = PROJECT_ROOT / 'data' / 'sandbox'
SESSION_NAME_PATTERN = re.compile(r'[^a-zA-Z0-9._-]+')


def ensure_sandbox_root() -> Path:
    SANDBOX_DATA_ROOT.mkdir(parents=True, exist_ok=True)
    return SANDBOX_DATA_ROOT


def normalize_session_name(name: str | None) -> str:
    raw = str(name or 'default').strip() or 'default'
    normalized = SESSION_NAME_PATTERN.sub('-', raw).strip('-.')
    return normalized or 'default'


def session_dir(session_name: str | None) -> Path:
    root = ensure_sandbox_root()
    path = root / normalize_session_name(session_name)
    path.mkdir(parents=True, exist_ok=True)
    return path


def proxy_log_path(session_name: str | None) -> Path:
    path = session_dir(session_name) / 'proxy_traffic.jsonl'
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def terminal_registry_path(session_name: str | None) -> Path:
    path = session_dir(session_name) / 'terminal_sessions.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except Exception:
        return default


def save_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')

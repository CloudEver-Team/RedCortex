"""Shared runtime helpers for toolset modules."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any


def project_root() -> Path:
    return Path(__file__).resolve().parents[3]


def session_name() -> str:
    return str(os.getenv("SANDBOX_SESSION_NAME", "default")).strip() or "default"


def session_dir() -> Path:
    root = project_root() / "data" / "sandbox" / session_name()
    root.mkdir(parents=True, exist_ok=True)
    return root


def normalize_token(value: str) -> str:
    return re.sub(r"[^a-zA-Z0-9._-]+", "-", str(value or "").strip()).strip("-.") or "default"


def terminal_registry_path() -> Path:
    return session_dir() / "terminal_sessions.json"


def load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def save_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _csv_env(name: str) -> frozenset[str]:
    raw = str(os.getenv(name, "")).strip()
    if not raw:
        return frozenset()
    return frozenset(item.strip() for item in raw.split(",") if item.strip())


def _env_bool(name: str, default: bool = True) -> bool:
    raw = str(os.getenv(name, "")).strip().lower()
    if not raw:
        return default
    if raw in {"1", "true", "yes", "on"}:
        return True
    if raw in {"0", "false", "no", "off"}:
        return False
    return default


def sandbox_agent_name() -> str:
    return str(os.getenv("SANDBOX_AGENT_NAME", "")).strip()


def sandbox_tool_profile() -> str:
    return str(os.getenv("SANDBOX_TOOL_PROFILE", "")).strip()


def sandbox_arena_id() -> str:
    return str(os.getenv("SANDBOX_ARENA_ID", "")).strip()


def sandbox_arena_name() -> str:
    return str(os.getenv("SANDBOX_ARENA_NAME", "")).strip()


def sandbox_arena_tool_budget() -> str:
    return str(os.getenv("SANDBOX_ARENA_TOOL_BUDGET", "")).strip()


def sandbox_arena_preferred_tools() -> frozenset[str]:
    return _csv_env("SANDBOX_ARENA_PREFERRED_TOOLS")


def allowed_capabilities() -> frozenset[str]:
    return _csv_env("SANDBOX_ALLOWED_CAPABILITIES")


def capability_allowed(name: str) -> bool:
    allowed = allowed_capabilities()
    if not allowed:
        # In managed sandbox mode (profile set), empty capabilities = deny all.
        # In dev/standalone mode (no profile), allow all for backward compatibility.
        return not sandbox_tool_profile()
    return str(name or "").strip() in allowed


def require_capability(name: str, operation: str = "") -> None:
    capability = str(name or "").strip()
    if capability_allowed(capability):
        return
    profile = sandbox_tool_profile() or "unknown"
    label = operation or capability or "operation"
    raise PermissionError(f"{label} is not allowed for sandbox tool profile `{profile}`.")


def allow_terminal() -> bool:
    return _env_bool("SANDBOX_ALLOW_TERMINAL", default=True)


def require_terminal(operation: str = "") -> None:
    if allow_terminal():
        return
    profile = sandbox_tool_profile() or "unknown"
    label = operation or "terminal access"
    raise PermissionError(f"{label} is not allowed for sandbox tool profile `{profile}`.")

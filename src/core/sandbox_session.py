"""Helpers for system-managed execute_code sandbox sessions."""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from uuid import uuid4

from src.core.run_events import CURRENT_ROUND_INDEX, CURRENT_RUN_ID, RUN_RESULTS

logger = logging.getLogger(__name__)
SESSION_NAME_PATTERN = re.compile(r"[^a-zA-Z0-9._-]+")
SANDBOX_SESSION_QUERY_PARAM = "sandbox_session_name"


def _sanitize_session_part(value: str) -> str:
    text = SESSION_NAME_PATTERN.sub("-", str(value or "").strip()).strip("-.")
    return text or "default"


def _sessions_state_path(run_id: str) -> Path | None:
    workspace_dir = str(RUN_RESULTS.get(run_id, {}).get("workspace_dir", "")).strip()
    if not workspace_dir:
        return None
    path = Path(workspace_dir) / "state" / "sessions.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _load_session_records(run_id: str) -> list[dict]:
    path = _sessions_state_path(run_id)
    if path is None or not path.exists():
        return []
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return []
    return payload if isinstance(payload, list) else []


def _save_session_records(run_id: str, records: list[dict]) -> None:
    path = _sessions_state_path(run_id)
    if path is None:
        return
    path.write_text(
        json.dumps(records, ensure_ascii=False, indent=2, default=str) + "\n",
        encoding="utf-8",
    )


def register_worker_sandbox_session(
    session_name: str,
    *,
    agent_name: str,
    branch_id: str = "",
    session_key: str = "",
    status: str = "active",
) -> None:
    run_id = _sanitize_session_part(CURRENT_RUN_ID.get() or "run")
    existing_records = _load_session_records(run_id)
    existing = next(
        (
            item
            for item in existing_records
            if str(item.get("session_name") or "").strip() == session_name
        ),
        {},
    )
    records = [
        item
        for item in existing_records
        if str(item.get("session_name") or "").strip() != session_name
    ]
    records.append(
        {
            "session_name": session_name,
            "agent_name": agent_name or str(existing.get("agent_name") or "").strip(),
            "branch_id": branch_id or str(existing.get("branch_id") or "").strip(),
            "session_key": session_key or str(existing.get("session_key") or "").strip(),
            "round_index": int(CURRENT_ROUND_INDEX.get() or 0),
            "status": status,
            "updated_at": datetime.now().isoformat(),
        }
    )
    _save_session_records(run_id, records)


def build_worker_sandbox_session_name(
    agent_name: str,
    *,
    branch_id: str = "",
    session_key: str = "",
    persist: bool = False,
) -> str:
    """Create a worker sandbox session name.

    When ``persist`` is enabled and ``session_key`` is set, the same branch/session_key
    pair resolves to a stable session name so requests.Session(), cookies, browser state
    and other kernel state can survive across tasks.
    """
    run_id = _sanitize_session_part(CURRENT_RUN_ID.get() or "run")
    round_index = int(CURRENT_ROUND_INDEX.get() or 0)
    agent_part = _sanitize_session_part(agent_name)
    if persist and str(session_key or "").strip():
        branch_part = _sanitize_session_part(branch_id or agent_name)
        session_part = _sanitize_session_part(session_key)
        session_name = f"{run_id}__{branch_part}__{session_part}"
        register_worker_sandbox_session(
            session_name,
            agent_name=agent_name,
            branch_id=branch_part,
            session_key=session_part,
            status="active",
        )
        return session_name
    nonce = uuid4().hex[:8]
    session_name = f"{run_id}__{agent_part}__r{round_index}__{nonce}"
    register_worker_sandbox_session(
        session_name,
        agent_name=agent_name,
        branch_id=agent_part,
        session_key="",
        status="ephemeral",
    )
    return session_name


def _with_sandbox_session_hint(url: str, session_name: str | None) -> str:
    parts = urlsplit(url)
    query_items = [
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if key != SANDBOX_SESSION_QUERY_PARAM
    ]
    if session_name:
        query_items.append((SANDBOX_SESSION_QUERY_PARAM, _sanitize_session_part(session_name)))
    query = urlencode(query_items)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, query, parts.fragment))


def _rewrite_worker_mcp_config(runtime_dir: str | Path, session_name: str | None) -> None:
    config_path = Path(runtime_dir) / ".mcp.json"
    if not config_path.is_file():
        return
    try:
        payload = json.loads(config_path.read_text(encoding="utf-8"))
    except Exception:
        logger.warning("failed to parse worker mcp config: %s", config_path)
        return

    servers = payload.get("mcpServers")
    if not isinstance(servers, dict):
        return
    sandbox_server = servers.get("sandbox")
    if not isinstance(sandbox_server, dict):
        return
    raw_url = str(sandbox_server.get("url") or "").strip()
    if not raw_url:
        return
    sandbox_server["type"] = "http"
    sandbox_server["url"] = _with_sandbox_session_hint(raw_url, session_name)
    config_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def configure_worker_sandbox_session(runtime_dir: str | Path, session_name: str) -> None:
    """Bind one worker runtime's sandbox MCP URL to a fresh internal session."""
    _rewrite_worker_mcp_config(runtime_dir, session_name)


def clear_worker_sandbox_session(runtime_dir: str | Path) -> None:
    """Remove the temporary session hint from one worker runtime's sandbox MCP URL."""
    _rewrite_worker_mcp_config(runtime_dir, None)


def cleanup_worker_sandbox_session(session_name: str, *, persist: bool = False) -> None:
    """Best-effort cleanup for one worker sandbox session."""
    if persist:
        register_worker_sandbox_session(
            session_name,
            agent_name="",
            status="active",
        )
        return
    try:
        from service.python_executor_mcp import python_executor
    except Exception:
        return
    try:
        python_executor.close_session(session_name)
        register_worker_sandbox_session(
            session_name,
            agent_name="",
            status="closed",
        )
    except Exception:
        pass


def cleanup_run_sandbox_sessions(run_id: str = "") -> None:
    resolved_run_id = _sanitize_session_part(run_id or CURRENT_RUN_ID.get() or "run")
    records = _load_session_records(resolved_run_id)
    if not records:
        return
    try:
        from service.python_executor_mcp import python_executor
    except Exception:
        return
    updated_records: list[dict] = []
    for item in records:
        session_name = str(item.get("session_name") or "").strip()
        if not session_name:
            continue
        try:
            python_executor.close_session(session_name)
        except Exception:
            pass
        updated_records.append({**item, "status": "closed", "updated_at": datetime.now().isoformat()})
    _save_session_records(resolved_run_id, updated_records)

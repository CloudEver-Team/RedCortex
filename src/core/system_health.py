"""Runtime readiness checks for the active web workflow."""

from __future__ import annotations

import importlib
import importlib.util
import os
import shutil
from datetime import UTC, datetime
from typing import Any, Callable

ACTIVE_TOOLSET_EXPORTS = ("terminal", "pentest")
ACTIVE_PENTEST_NAMESPACES = ("http", "scan", "ad", "oob", "payload")


def _check(name: str, probe: Callable[[], Any]) -> dict[str, Any]:
    try:
        value = probe()
    except Exception as exc:
        return {
            "ok": False,
            "detail": f"{type(exc).__name__}: {exc}",
        }
    return {
        "ok": True,
        "detail": str(value or "ok"),
    }


def _import_module(name: str):
    return importlib.import_module(name)


def _load_toolset_attr(name: str) -> Any:
    import toolset

    return getattr(toolset, name)


def _assert_tmux_available() -> str:
    tmux_path = shutil.which("tmux")
    if not tmux_path:
        raise RuntimeError("tmux binary is not installed or not on PATH")
    return tmux_path


def _assert_python_module(name: str) -> str:
    if importlib.util.find_spec(name) is None:
        raise RuntimeError(f"python module `{name}` is not installed")
    return name


def _load_ctfsolver_probe() -> str:
    from src.integrations.providers.ctfsolver_provider import _load_module

    _load_module("addons.request")
    return "addons.request"


def _load_luaniao_probe() -> str:
    from src.integrations.providers.luaniao_provider import _load_service_module

    _load_service_module()
    return "tools.mcp_service"


def collect_system_health() -> dict[str, Any]:
    checks: dict[str, dict[str, Any]] = {
        "toolset_root": _check(
            "toolset_root",
            lambda: f"exports={list(_import_module('toolset').__all__)}",
        ),
        "toolset_terminal": _check("toolset_terminal", lambda: type(_load_toolset_attr("terminal")).__name__),
        "toolset_terminal_tmux": _check("toolset_terminal_tmux", _assert_tmux_available),
        "toolset_terminal_libtmux": _check("toolset_terminal_libtmux", lambda: _assert_python_module("libtmux")),
        "toolset_pentest": _check("toolset_pentest", lambda: type(_load_toolset_attr("pentest")).__name__),
        "provider_ctfsolver": _check("provider_ctfsolver", _load_ctfsolver_probe),
        "provider_luaniao": _check("provider_luaniao", _load_luaniao_probe),
    }
    for namespace in ACTIVE_PENTEST_NAMESPACES:
        checks[f"toolset_pentest_{namespace}"] = _check(
            f"toolset_pentest_{namespace}",
            lambda namespace=namespace: type(getattr(_load_toolset_attr("pentest"), namespace)).__name__,
        )

    failed = [name for name, payload in checks.items() if not payload.get("ok")]
    status = "ok" if not failed else "error"
    exports = []
    try:
        exports = list(_import_module("toolset").__all__)
    except Exception:
        exports = []
    return {
        "status": status,
        "checked_at": datetime.now(UTC).isoformat(),
        "strict_startup": strict_startup_enabled(),
        "active_toolset_exports": exports,
        "failed_checks": failed,
        "checks": checks,
    }


def strict_startup_enabled() -> bool:
    raw = str(os.getenv("WEB_STRICT_STARTUP", "1")).strip().lower()
    return raw not in {"0", "false", "no", "off"}


def summarize_failed_checks(health: dict[str, Any]) -> str:
    parts: list[str] = []
    for name in health.get("failed_checks", []):
        payload = health.get("checks", {}).get(name, {})
        parts.append(f"{name}: {payload.get('detail', 'unknown error')}")
    return "; ".join(parts)


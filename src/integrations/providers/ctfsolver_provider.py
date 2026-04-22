"""Thin wrappers around selected ctfSolver addons."""

from __future__ import annotations

import importlib
from typing import Any

from src.integrations.providers._paths import ensure_import_path, ensure_project_namespace_path, resolve_provider_root

CTFSOLVER_AGENT_ROOT = resolve_provider_root(
    env_var="CTFSOLVER_AGENT_ROOT",
    relative_path="其他项目/ctfSolver/agent",
    provider_label="ctfSolver provider",
)


def _ensure_import_path() -> None:
    ensure_project_namespace_path()
    ensure_import_path(CTFSOLVER_AGENT_ROOT)


def _load_module(name: str):
    _ensure_import_path()
    try:
        return importlib.import_module(name)
    except ModuleNotFoundError as exc:
        raise RuntimeError(
            f"Failed to import `{name}` from ctfSolver root `{CTFSOLVER_AGENT_ROOT}`. "
            "Check that the project is present and `CTFSOLVER_AGENT_ROOT` points to the agent directory."
        ) from exc


class CtfSolverProvider:
    @staticmethod
    def request(params: dict[str, Any]) -> dict[str, Any]:
        module = _load_module("addons.request")
        return module.run(dict(params or {}))

    @staticmethod
    def response_diff(request_json_1: dict[str, Any], request_json_2: dict[str, Any]) -> dict[str, Any]:
        module = _load_module("addons.distinguish")
        return module.run(dict(request_json_1 or {}), dict(request_json_2 or {}))

    @staticmethod
    def fuzz(params: dict[str, Any]) -> Any:
        module = _load_module("addons.fuzz")
        return module.run(dict(params or {}))

    @staticmethod
    def base64_decode(value: str) -> str:
        module = _load_module("addons.base64decode")
        return str(module.run(str(value or "")))

    @staticmethod
    def js_obfuscate(code: str) -> str:
        module = _load_module("addons.jsfuck")
        return str(module.jsfuck(str(code or "")))

    @staticmethod
    def php_filter_chain(payload: str) -> str:
        module = _load_module("addons.php_filter_chain")
        return str(module.run(str(payload or "")))

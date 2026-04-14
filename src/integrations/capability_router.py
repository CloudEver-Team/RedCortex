"""Unified capability router for external provider-backed actions."""

from __future__ import annotations

from typing import Any

from src.integrations.providers.ctfsolver_provider import CtfSolverProvider
from src.integrations.providers.luaniao_provider import LuaN1aoProvider


def http_request(*, engine: str = "ctf", **kwargs: Any) -> Any:
    normalized = str(engine or "ctf").strip().lower()
    if normalized in {"luaniao", "lua", "luaniaoagent"}:
        return LuaN1aoProvider.http_request(**kwargs)
    return CtfSolverProvider.request(kwargs)


def response_diff(request_json_1: dict[str, Any], request_json_2: dict[str, Any]) -> Any:
    return CtfSolverProvider.response_diff(request_json_1, request_json_2)


def fuzz(**kwargs: Any) -> Any:
    return CtfSolverProvider.fuzz(kwargs)


def concurrency_test(**kwargs: Any) -> Any:
    return LuaN1aoProvider.concurrency_test(**kwargs)


def dirsearch_scan(**kwargs: Any) -> Any:
    return LuaN1aoProvider.dirsearch_scan(**kwargs)


def nmap_scan(**kwargs: Any) -> Any:
    return LuaN1aoProvider.nmap_scan(**kwargs)


def nuclei_scan(**kwargs: Any) -> Any:
    return LuaN1aoProvider.nuclei_scan(**kwargs)


def search_exploit(**kwargs: Any) -> Any:
    return LuaN1aoProvider.search_exploit(**kwargs)


def view_exploit(**kwargs: Any) -> Any:
    return LuaN1aoProvider.view_exploit(**kwargs)


def smb_enum(**kwargs: Any) -> Any:
    return LuaN1aoProvider.smb_enum(**kwargs)


def ldap_search(**kwargs: Any) -> Any:
    return LuaN1aoProvider.ldap_search(**kwargs)


def kerberos_user_enum(**kwargs: Any) -> Any:
    return LuaN1aoProvider.kerberos_user_enum(**kwargs)


def start_payload_server(**kwargs: Any) -> Any:
    return LuaN1aoProvider.start_payload_server(**kwargs)


def stop_payload_server(**kwargs: Any) -> Any:
    return LuaN1aoProvider.stop_payload_server(**kwargs)


def get_payload_server_logs(**kwargs: Any) -> Any:
    return LuaN1aoProvider.get_payload_server_logs(**kwargs)


def base64_decode(value: str) -> str:
    return CtfSolverProvider.base64_decode(value)


def js_obfuscate(code: str) -> str:
    return CtfSolverProvider.js_obfuscate(code)


def php_filter_chain(payload: str) -> str:
    return CtfSolverProvider.php_filter_chain(payload)

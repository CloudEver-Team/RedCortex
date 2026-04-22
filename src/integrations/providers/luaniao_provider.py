"""Bridge selected LuaN1aoAgent tools into the current process."""

from __future__ import annotations

import asyncio
import importlib
import json
import threading
from concurrent.futures import Future
from typing import Any, Callable

from src.integrations.providers._paths import ensure_import_path, ensure_project_namespace_path, resolve_provider_root

LUANIAO_ROOT = resolve_provider_root(
    env_var="LUANIAO_ROOT",
    relative_path="其他项目/LuaN1aoAgent",
    provider_label="LuaN1ao provider",
)


def _ensure_import_path() -> None:
    ensure_project_namespace_path()
    ensure_import_path(LUANIAO_ROOT)


def _maybe_parse_json(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    text = value.strip()
    if not text or text[0] not in "{[":
        return value
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return value


class _AsyncLoopRuntime:
    def __init__(self) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()

    def _bootstrap(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        self._ready.set()
        loop.run_forever()

    def ensure_started(self) -> asyncio.AbstractEventLoop:
        if self._loop is not None:
            return self._loop
        self._thread = threading.Thread(
            target=self._bootstrap,
            name="luaniao-provider-loop",
            daemon=True,
        )
        self._thread.start()
        self._ready.wait(timeout=5)
        if self._loop is None:
            raise RuntimeError("failed to start LuaN1ao provider event loop")
        return self._loop

    def run(self, factory: Callable[[], Any]) -> Any:
        loop = self.ensure_started()

        async def _invoke() -> Any:
            result = factory()
            if asyncio.iscoroutine(result):
                return await result
            return result

        future: Future[Any] = asyncio.run_coroutine_threadsafe(_invoke(), loop)
        return future.result()


_RUNTIME = _AsyncLoopRuntime()


def _load_service_module():
    _ensure_import_path()
    try:
        return importlib.import_module("tools.mcp_service")
    except ModuleNotFoundError as exc:
        raise RuntimeError(
            f"Failed to import `tools.mcp_service` from LuaN1ao root `{LUANIAO_ROOT}`. "
            "Check that the project is present and `LUANIAO_ROOT` points to the repository root."
        ) from exc


class LuaN1aoProvider:
    @staticmethod
    def _call(tool_name: str, **kwargs: Any) -> Any:
        def _factory() -> Any:
            module = _load_service_module()
            fn = getattr(module, tool_name)
            return fn(**kwargs)

        return _maybe_parse_json(_RUNTIME.run(_factory))

    @classmethod
    def http_request(cls, **kwargs: Any) -> Any:
        return cls._call("http_request", **kwargs)

    @classmethod
    def concurrency_test(cls, **kwargs: Any) -> Any:
        return cls._call("concurrency_test", **kwargs)

    @classmethod
    def nmap_scan(cls, **kwargs: Any) -> Any:
        return cls._call("nmap_scan", **kwargs)

    @classmethod
    def dirsearch_scan(cls, **kwargs: Any) -> Any:
        return cls._call("dirsearch_scan", **kwargs)

    @classmethod
    def nuclei_scan(cls, **kwargs: Any) -> Any:
        return cls._call("nuclei_scan", **kwargs)

    @classmethod
    def search_exploit(cls, **kwargs: Any) -> Any:
        return cls._call("search_exploit", **kwargs)

    @classmethod
    def view_exploit(cls, **kwargs: Any) -> Any:
        return cls._call("view_exploit", **kwargs)

    @classmethod
    def smb_enum(cls, **kwargs: Any) -> Any:
        return cls._call("smb_enum", **kwargs)

    @classmethod
    def ldap_search(cls, **kwargs: Any) -> Any:
        return cls._call("ldap_search", **kwargs)

    @classmethod
    def kerberos_user_enum(cls, **kwargs: Any) -> Any:
        return cls._call("kerberos_user_enum", **kwargs)

    @classmethod
    def start_payload_server(cls, **kwargs: Any) -> Any:
        return cls._call("start_payload_server", **kwargs)

    @classmethod
    def stop_payload_server(cls, **kwargs: Any) -> Any:
        return cls._call("stop_payload_server", **kwargs)

    @classmethod
    def get_payload_server_logs(cls, **kwargs: Any) -> Any:
        return cls._call("get_payload_server_logs", **kwargs)

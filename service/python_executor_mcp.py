from __future__ import annotations

import argparse
import json
import logging
import os
import re
import shutil
import sys
import time
from pathlib import Path
from queue import Empty
from typing import Annotated, Optional

import nbformat
from jupyter_client import KernelManager
from mcp.server.fastmcp import FastMCP
from mcp.server.lowlevel.server import request_ctx
from mcp.server.streamable_http import MCP_SESSION_ID_HEADER
from nbformat import v4 as nbf

from src.core.knowledge_search import search_knowledge

logger = logging.getLogger(__name__)


PROJECT_ROOT = Path(__file__).resolve().parents[1]
NOTEBOOK_ROOT = PROJECT_ROOT / "data" / "sandbox" / "kernels"
NOTEBOOK_ROOT.mkdir(parents=True, exist_ok=True)
SESSION_QUERY_PARAM = "sandbox_session_name"
SESSION_TOKEN_PATTERN = re.compile(r"[^\w\-.]")
DEFAULT_SESSION_TTL_SECONDS = int(os.getenv("SANDBOX_SESSION_TTL_SECONDS", "1800") or "1800")


def _sanitize_session_token(name: str) -> str:
    return SESSION_TOKEN_PATTERN.sub("_", str(name or "default")).strip("_.") or "default"


def _current_mcp_request():
    try:
        return request_ctx.get().request
    except LookupError:
        return None


def _resolve_managed_session_name() -> str:
    """Resolve the internal Python session from the current MCP request."""
    request = _current_mcp_request()
    if request is None:
        return "default"

    try:
        requested_session_name = str(request.query_params.get(SESSION_QUERY_PARAM, "")).strip()
    except Exception:
        requested_session_name = ""
    if requested_session_name:
        return _sanitize_session_token(requested_session_name)

    try:
        mcp_session_id = str(request.headers.get(MCP_SESSION_ID_HEADER, "")).strip()
    except Exception:
        mcp_session_id = ""
    if mcp_session_id:
        return f"mcp-{_sanitize_session_token(mcp_session_id)}"

    return "default"


class PythonExecutor:
    def __init__(self, path: Path = NOTEBOOK_ROOT):
        self.path = Path(path)
        self.sessions: dict[str, dict] = {}
        self.session_env_overrides: dict[str, dict[str, str]] = {}
        self.session_ttl_seconds = max(60, DEFAULT_SESSION_TTL_SECONDS)
        self.path.mkdir(parents=True, exist_ok=True)

    def _sanitize_filename(self, name: str) -> str:
        return re.sub(r"[^\w\-.]", "_", str(name or "default"))

    def _session_dir(self, session_name: str) -> Path:
        path = self.path / self._sanitize_filename(session_name)
        path.mkdir(parents=True, exist_ok=True)
        return path

    def _kernel_session_dir(self, session_name: str) -> Path:
        return self.path / self._sanitize_filename(session_name)

    def _external_session_dir(self, session_name: str) -> Path:
        return PROJECT_ROOT / "data" / "sandbox" / self._sanitize_filename(session_name)

    def _notebook_path(self, session_name: str) -> Path:
        session_path = self._session_dir(session_name)
        return session_path / f"{self._sanitize_filename(session_name)}.ipynb"

    def _kernel_env(self, session_name: str) -> dict[str, str]:
        env = os.environ.copy()
        python_path_parts = [str(PROJECT_ROOT), env.get("PYTHONPATH", "")]
        env["PYTHONPATH"] = os.pathsep.join(part for part in python_path_parts if part)
        env["SANDBOX_SESSION_NAME"] = session_name
        env["PYTHONUNBUFFERED"] = "1"
        env.update(self.session_env_overrides.get(session_name, {}))
        return env

    def configure_session_environment(self, session_name: str, env_overrides: dict[str, str] | None) -> None:
        normalized = {
            str(key): str(value)
            for key, value in dict(env_overrides or {}).items()
            if str(key).strip()
        }
        if not normalized:
            return
        merged = dict(self.session_env_overrides.get(session_name, {}))
        merged.update(normalized)
        self.session_env_overrides[session_name] = merged
        if session_name in self.sessions:
            self._apply_env_overrides_to_kernel(session_name, normalized)

    def _apply_env_overrides_to_kernel(self, session_name: str, env_overrides: dict[str, str]) -> None:
        session = self.sessions.get(session_name)
        if not session or not env_overrides:
            return
        client = session.get("client")
        if client is None:
            return
        assignments = "\n".join(
            f"os.environ[{json.dumps(key)}] = {json.dumps(value)}"
            for key, value in env_overrides.items()
        )
        sync_code = f"import os\n{assignments}\n"
        try:
            msg_id = client.execute(sync_code)
            deadline = time.time() + 3
            while time.time() < deadline:
                try:
                    msg = client.get_iopub_msg(timeout=0.1)
                except Empty:
                    continue
                if msg["parent_header"].get("msg_id") != msg_id:
                    continue
                if msg["header"]["msg_type"] == "status" and msg["content"]["execution_state"] == "idle":
                    break
        except Exception as exc:
            logger.warning("Failed to inject env vars into kernel session: %s", exc)

    def _create_session(self, session_name: str) -> dict:
        self._cleanup_expired_sessions()
        km = KernelManager(
            kernel_name="python3",
            kernel_cmd=[sys.executable, "-m", "ipykernel_launcher", "-f", "{connection_file}"],
        )
        session_dir = self._session_dir(session_name)
        km.start_kernel(env=self._kernel_env(session_name), cwd=str(session_dir))
        client = km.client()
        client.start_channels()
        try:
            client.wait_for_ready(timeout=10)
        except RuntimeError:
            client.stop_channels()
            km.shutdown_kernel(now=True)
            raise RuntimeError("Kernel did not start in time.")

        # Auto-import toolset so agents don't need to manually import it
        self._run_startup_code(client)

        notebook = nbf.new_notebook()
        session = {
            "km": km,
            "client": client,
            "notebook": notebook,
            "filepath": self._notebook_path(session_name),
            "execution_count": 1,
            "session_dir": session_dir,
            "created_at": time.time(),
            "last_used_at": time.time(),
            "configured_env": dict(self.session_env_overrides.get(session_name, {})),
        }
        self.sessions[session_name] = session
        return session

    @staticmethod
    def _run_startup_code(client) -> None:
        """Execute startup code in a fresh kernel (auto-import toolset)."""
        startup = "import toolset\n"
        try:
            msg_id = client.execute(startup)
            deadline = time.time() + 5
            while time.time() < deadline:
                try:
                    msg = client.get_iopub_msg(timeout=0.2)
                except Empty:
                    continue
                if msg["parent_header"].get("msg_id") != msg_id:
                    continue
                if msg["header"]["msg_type"] == "status" and msg["content"]["execution_state"] == "idle":
                    break
        except Exception as exc:
            logger.warning("Startup code failed (non-fatal): %s", exc)

    def _cleanup_expired_sessions(self) -> None:
        now = time.time()
        expired = [
            session_name
            for session_name, session in self.sessions.items()
            if now - float(session.get("last_used_at") or 0.0) > self.session_ttl_seconds
        ]
        for session_name in expired:
            self.close_session(session_name)

    def _format_output(self, output_objects) -> list[dict]:
        formatted_outputs: list[dict] = []
        for out in output_objects:
            output_type = out.output_type
            if output_type == "stream":
                formatted_outputs.append(
                    {
                        "type": "stream",
                        "name": out.name,
                        "text": out.text,
                    }
                )
            elif output_type == "execute_result":
                formatted_outputs.append(
                    {
                        "type": "execute_result",
                        "data": dict(out.data),
                        "execution_count": out.execution_count,
                    }
                )
            elif output_type == "display_data":
                formatted_outputs.append(
                    {
                        "type": "display_data",
                        "data": dict(out.data),
                    }
                )
            elif output_type == "error":
                formatted_outputs.append(
                    {
                        "type": "error",
                        "ename": out.ename,
                        "evalue": out.evalue,
                        "traceback": out.traceback,
                    }
                )
        return formatted_outputs

    def execute_code(self, session_name: str, code: str, timeout: int = 10) -> list[dict]:
        self._cleanup_expired_sessions()
        if session_name not in self.sessions:
            self._create_session(session_name)

        session = self.sessions[session_name]
        session["last_used_at"] = time.time()
        client = session["client"]
        km = session["km"]
        notebook = session["notebook"]
        filepath: Path = session["filepath"]
        exec_count = session["execution_count"]

        cell = nbf.new_code_cell(code, execution_count=exec_count)
        cell.outputs = []
        notebook.cells.append(cell)
        filepath.write_text(nbformat.writes(notebook), encoding="utf-8")

        msg_id = client.execute(code)
        output_objects = []
        start_time = time.time()
        shell_reply_received = False

        try:
            while True:
                elapsed = time.time() - start_time
                if elapsed > timeout:
                    timeout_message = f"Execution timeout after {timeout} seconds. Attempting to interrupt..."
                    output_objects.append(
                        nbf.new_output("display_data", data={"text/plain": f"[SYSTEM] {timeout_message}"})
                    )
                    try:
                        km.interrupt_kernel()
                        time.sleep(1)
                        try:
                            while True:
                                msg = client.get_iopub_msg(timeout=0.1)
                                if msg["parent_header"].get("msg_id") == msg_id:
                                    if msg["header"]["msg_type"] == "status" and msg["content"]["execution_state"] == "idle":
                                        break
                        except Empty:
                            pass
                        output_objects.append(
                            nbf.new_output(
                                "display_data",
                                data={"text/plain": "[SYSTEM] Kernel interrupted. Session state preserved."},
                            )
                        )
                    except Exception as exc:
                        output_objects.append(
                            nbf.new_output(
                                "display_data",
                                data={"text/plain": f"[SYSTEM] Failed to interrupt kernel: {exc!r}"},
                            )
                        )
                    break

                try:
                    msg = client.get_iopub_msg(timeout=0.1)
                    if msg["parent_header"].get("msg_id") != msg_id:
                        continue

                    msg_type = msg["header"]["msg_type"]
                    content = msg["content"]

                    if msg_type == "status" and content["execution_state"] == "idle":
                        break
                    if msg_type == "stream":
                        output_objects.append(
                            nbf.new_output("stream", name=content.get("name", "stdout"), text=content.get("text", ""))
                        )
                    elif msg_type == "execute_result":
                        output_objects.append(
                            nbf.new_output(
                                "execute_result",
                                data=content.get("data", {}),
                                execution_count=exec_count,
                            )
                        )
                    elif msg_type == "display_data":
                        output_objects.append(nbf.new_output("display_data", data=content.get("data", {})))
                    elif msg_type == "error":
                        output_objects.append(
                            nbf.new_output(
                                "error",
                                ename=content.get("ename", ""),
                                evalue=content.get("evalue", ""),
                                traceback=content.get("traceback", []),
                            )
                        )
                except Empty:
                    if not shell_reply_received:
                        try:
                            client.get_shell_msg(timeout=0.1)
                            shell_reply_received = True
                        except Empty:
                            pass
                    continue
        except Exception as exc:
            output_objects.append(
                nbf.new_output(
                    "display_data",
                    data={"text/plain": f"[SYSTEM] Failed to execute code or retrieve output: {exc!r}"},
                )
            )

        cell.outputs = output_objects
        filepath.write_text(nbformat.writes(notebook), encoding="utf-8")
        session["execution_count"] += 1
        session["last_used_at"] = time.time()
        return self._format_output(output_objects)

    def close_session(self, session_name: str) -> bool:
        self.session_env_overrides.pop(session_name, None)
        if session_name not in self.sessions:
            self._cleanup_external_session_artifacts(session_name)
            self._delete_session_artifacts(session_name)
            return False
        session = self.sessions.pop(session_name)
        self._cleanup_kernel_state(session)
        session["client"].stop_channels()
        session["km"].shutdown_kernel(now=True)
        self._cleanup_external_session_artifacts(session_name)
        self._delete_session_artifacts(session_name, session)
        return True

    def close_all_sessions(self) -> None:
        for session_name in list(self.sessions.keys()):
            self.close_session(session_name)

    def _cleanup_kernel_state(self, session: dict) -> None:
        return

    def _cleanup_external_session_artifacts(self, session_name: str) -> None:
        import json
        import subprocess

        registry_path = self._external_session_dir(session_name) / "terminal_sessions.json"
        if not registry_path.exists():
            return
        try:
            registry = json.loads(registry_path.read_text(encoding="utf-8"))
        except Exception:
            registry = []
        if not isinstance(registry, list):
            registry = []
        for item in registry:
            tmux_name = str(item.get("tmux_name") or "")
            if not tmux_name:
                continue
            try:
                subprocess.run(["tmux", "kill-session", "-t", tmux_name], capture_output=True, text=True)
            except Exception:
                pass
        try:
            registry_path.write_text("[]\n", encoding="utf-8")
        except Exception:
            pass

    def _delete_session_artifacts(self, session_name: str, session: dict | None = None) -> None:
        kernel_session_dir = Path(session.get("session_dir")) if session else self._kernel_session_dir(session_name)
        external_session_dir = self._external_session_dir(session_name)
        for path in (kernel_session_dir, external_session_dir):
            try:
                shutil.rmtree(path, ignore_errors=True)
            except Exception:
                pass


mcp = FastMCP(
    name="sandbox",
    instructions=(
        "Execute Python code in a stateful Jupyter kernel. "
        "Inside the kernel, `import toolset` exposes terminal and pentest helpers. "
        "Knowledge retrieval is available as a dedicated MCP tool."
    ),
    streamable_http_path="/",
)
python_executor = PythonExecutor()


@mcp.tool()
def execute_code(
    code: Annotated[str, "Python code to run. Multi-line code is supported."],
    timeout: Annotated[Optional[int], "Maximum runtime in seconds. Timeout interrupts the cell but keeps the session alive."] = 30,
) -> list[dict]:
    """
    Run Python code in a stateful Jupyter kernel.

    - Variables, imports, and objects persist across calls within the same system-managed sandbox session.
    - `import toolset` gives access to:
      - `toolset.terminal.*`
      - `toolset.pentest.*`
    """
    resolved_session_name = _resolve_managed_session_name()
    return python_executor.execute_code(
        session_name=resolved_session_name,
        code=code,
        timeout=int(timeout or 30),
    )


@mcp.tool()
def knowledge_search(
    query: Annotated[str, "What you want to search in the local knowledge base."],
    sources: Annotated[str, "Required source selector. Explicitly specify ht / hth / patt / skill, or a comma-separated combination. ht=HackTricks for general offensive, infra, AD, cloud, containers, and privesc; hth=HowToHunt for web/SRC, auth, and business-logic testing ideas; patt=PayloadsAllTheThings for payloads, exploitation patterns, and cheat sheets; skill=local Skill Library for structured playbooks and reusable step-by-step workflows."],
    task_context: Annotated[str, "Optional task-specific context used to improve ranking."] = "",
    max_docs: Annotated[Optional[int], "Maximum number of documents to return."] = 3,
) -> dict:
    """Search the local knowledge base as a dedicated MCP tool."""
    return search_knowledge(
        query=query,
        task_context=task_context,
        max_docs=int(max_docs or 3),
        sources=sources,
    )


sandbox_mcp_app = mcp.streamable_http_app()
sandbox_mcp_session_manager = mcp.session_manager


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--host", type=str, default="0.0.0.0")
    args = parser.parse_args()
    # mcp SDK (mcp.server.fastmcp) reads host/port from settings, not run() args
    mcp.settings.host = args.host
    mcp.settings.port = args.port
    mcp.run(transport="streamable-http")

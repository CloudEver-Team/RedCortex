import subprocess
import psutil
import os
import time
import shutil
from typing import Annotated, Optional
import libtmux

from core import tool, toolset, namespace
from .._runtime import (
    require_terminal,
    load_json,
    normalize_token,
    save_json,
    session_dir,
    session_name,
    terminal_registry_path,
)

namespace()

@toolset()
class Terminal:
    def __init__(self):
        self.server = libtmux.Server()

    def _registry(self) -> list[dict]:
        registry = load_json(terminal_registry_path(), [])
        return registry if isinstance(registry, list) else []

    def _save_registry(self, registry: list[dict]) -> None:
        save_json(terminal_registry_path(), registry)

    def _tmux_name(self, local_id: int) -> str:
        return f"sandbox_{normalize_token(session_name())}_{int(local_id)}"

    def _find_entry(self, session_id: int) -> dict | None:
        for item in self._registry():
            if int(item.get("session_id", -1)) == int(session_id):
                return item
        return None

    @tool()
    def list_sessions(self) -> list:
        """List terminal sessions."""
        require_terminal("toolset.terminal.list_sessions")
        items = []
        for entry in self._registry():
            tmux_name = str(entry.get("tmux_name") or self._tmux_name(int(entry.get("session_id", 0))))
            if self.server.has_session(tmux_name):
                items.append(int(entry.get("session_id", 0)))
        return items

    @tool()    
    def kill_session(self, session_id: int):
        """kill a session"""
        require_terminal("toolset.terminal.kill_session")
        entry = self._find_entry(session_id)
        known_ids = [str(item.get("session_id")) for item in self._registry()]
        if not entry:
            return f"No session found with id: {session_id}. Here are session ids: {', '.join(known_ids)}"
        tmux_name = str(entry.get("tmux_name") or self._tmux_name(session_id))
        sessions = self.server.sessions.filter(session_name=tmux_name)
        if sessions:
            sessions[0].kill()
        registry = [item for item in self._registry() if int(item.get("session_id", -1)) != int(session_id)]
        self._save_registry(registry)

    @tool()
    def new_session(self) -> int:
        """Open a new terminal window as a new session."""
        require_terminal("toolset.terminal.new_session")
        registry = self._registry()
        local_id = max((int(item.get("session_id", 0)) for item in registry), default=-1) + 1
        tmux_name = self._tmux_name(local_id)
        session = self.server.new_session(
            session_name=tmux_name,
            attach=False,
            start_directory=str(session_dir()),
        )
        session.set_option('status', 'off')
        session_id = int(local_id)
        registry.append(
            {
                "session_id": session_id,
                "tmux_name": tmux_name,
                "cwd": str(session_dir()),
                "created_at": time.time(),
            }
        )
        self._save_registry(registry)
        if not os.getenv('NO_VISION') and shutil.which("xfce4-terminal"):
            xfce4_terminal_running = any('xfce4-terminal' in p.name() for p in psutil.process_iter())
            proc = subprocess.Popen(["xfce4-terminal", "--title", f"AI-Terminal-{session_id}", "--command", f"tmux attach-session -t {tmux_name}", "--hide-scrollbar"])
            if xfce4_terminal_running:
                proc.wait()
            else:
                time.sleep(0.5)
            session.set_option('destroy-unattached', 'on')
        return session_id

    @tool()
    def get_output(
            self,
            session_id: int,
            start: Annotated[Optional[str],"Specify the starting line number. Zero is the first line of the visible pane. Positive numbers are lines in the visible pane. Negative numbers are lines in the history. - is the start of the history. Default: None"] = "",
            end: Annotated[Optional[str],"Specify the ending line number. Zero is the first line of the visible pane. Positive numbers are lines in the visible pane. Negative numbers are lines in the history. - is the end of the visible pane Default: None"] = ""
        ) -> str:
        """Get the output of a terminal session by session id."""
        require_terminal("toolset.terminal.get_output")
        entry = self._find_entry(session_id)
        known_ids = [str(item.get("session_id")) for item in self._registry()]
        if not entry:
            return f"No session found with id: {session_id}. Here are session ids: {', '.join(known_ids)}"
        tmux_name = str(entry.get("tmux_name") or self._tmux_name(session_id))
        sessions = self.server.sessions.filter(session_name=tmux_name)
        if not sessions:
            return f"No session found with id: {session_id}. Here are session ids: {', '.join(known_ids)}"
        session = sessions[0]
        return '\n'.join(session.windows[0].panes[0].capture_pane(start, end))

    @tool()
    def send_keys(self, session_id: int, keys: Annotated[str,"Text or input into terminal window"], enter: Annotated[bool,"Send enter after sending the input."]) -> str:
        """
        Send keys to a terminal session by session id.

        Examaple:
            To execute 'whoami' command: 
            ```
            import toolset

            toolset.terminal.send_keys(session_id=0, keys="whoami", enter=True)
            ```

            To press Ctrl+c: 
            ```
            toolset.terminal.send_keys(session_id=0, keys="C-c", enter=False)
            ```
            
            To press Esc:
            ```
            toolset.terminal.send_keys(session_id=0, keys="C-[", enter=False)
            ```

            To press up arrow: 
            ```
            toolset.terminal.send_keys(session_id=0, keys="C-Up", enter=False)
            ```

            To press tab: 
            ```
            toolset.terminal.send_keys(session_id=0, keys="C-i", enter=False)
            ```

            After execution, it will wait for 1 second before returning the result. If the command is not completed at this time, you need to call the relevant function again to view the pane output
        """
        require_terminal("toolset.terminal.send_keys")
        entry = self._find_entry(session_id)
        known_ids = [str(item.get("session_id")) for item in self._registry()]
        if not entry:
            return f"No session found with id: {session_id}. Here are session ids: {', '.join(known_ids)}"
        tmux_name = str(entry.get("tmux_name") or self._tmux_name(session_id))
        sessions = self.server.sessions.filter(session_name=tmux_name)
        if not sessions:
            return f"No session found with id: {session_id}. Here are session ids: {', '.join(known_ids)}"
        session = sessions[0]
        session.windows[0].panes[0].send_keys(keys, enter=enter)
        time.sleep(1)
        return '\n'.join(session.windows[0].panes[0].capture_pane())

import subprocess
import psutil
import os
import time
import shutil
from pathlib import Path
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

PROXYCHAINS_CONF_PATH = Path("/etc/proxychains4.conf")

@toolset()
class Terminal:
    def __init__(self):
        self.server = libtmux.Server()
        self._route_configured = False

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

    @tool()
    def configure_route(
        self,
        proxies: Annotated[list, "Proxy chain list, e.g. [{'type':'socks5','host':'127.0.0.1','port':1080}]. Order = chain order for multi-hop."],
        chain_mode: Annotated[str, "Proxy chain mode: strict_chain (ordered, all must work), dynamic_chain (ordered, skip dead), or random_chain."] = "strict_chain",
    ) -> str:
        """
        Configure proxy routing chain by writing /etc/proxychains4.conf.

        Call this ONCE after establishing your tunnel (SSH -D / chisel / socat),
        then use send_keys_routed() to execute commands through the proxy chain.

        Example:
            ```
            # After setting up: ssh -D 1080 pivot_host
            toolset.terminal.configure_route(
                proxies=[{"type": "socks5", "host": "127.0.0.1", "port": 1080}]
            )
            ```

        Multi-hop example (pivot1 → pivot2):
            ```
            toolset.terminal.configure_route(
                proxies=[
                    {"type": "socks5", "host": "127.0.0.1", "port": 1080},
                    {"type": "socks5", "host": "127.0.0.1", "port": 1081},
                ],
                chain_mode="strict_chain"
            )
            ```
        """
        require_terminal("toolset.terminal.configure_route")

        if not shutil.which("proxychains4") and not shutil.which("proxychains"):
            return "ERROR: proxychains4 not found. Install with: apt install -y proxychains4"

        if not proxies or not isinstance(proxies, list):
            return "ERROR: proxies must be a non-empty list of proxy dicts."

        valid_modes = ("strict_chain", "dynamic_chain", "random_chain")
        if chain_mode not in valid_modes:
            return f"ERROR: chain_mode must be one of {valid_modes}"

        proxy_lines = []
        for p in proxies:
            ptype = str(p.get("type", "socks5")).strip()
            host = str(p.get("host", "")).strip()
            port = str(p.get("port", "")).strip()
            if not host or not port:
                return f"ERROR: each proxy needs 'host' and 'port'. Got: {p}"
            user = str(p.get("user", "")).strip()
            passwd = str(p.get("pass", "")).strip()
            line = f"{ptype}\t{host}\t{port}"
            if user:
                line += f"\t{user}\t{passwd}"
            proxy_lines.append(line)

        conf = (
            f"# Auto-generated by toolset.terminal.configure_route\n"
            f"{chain_mode}\n"
            f"proxy_dns\n"
            f"quiet_mode\n"
            f"\n"
            f"[ProxyList]\n"
            + "\n".join(proxy_lines)
            + "\n"
        )

        try:
            PROXYCHAINS_CONF_PATH.write_text(conf, encoding="utf-8")
        except PermissionError:
            subprocess.run(
                ["bash", "-c", f"echo {shutil.quote(conf)} > {PROXYCHAINS_CONF_PATH}"],
                capture_output=True, text=True,
            )

        self._route_configured = True
        return f"Route configured: {chain_mode}, {len(proxies)} proxy(ies). Use send_keys_routed() to execute commands through this chain."

    @tool()
    def send_keys_routed(
        self,
        session_id: int,
        keys: Annotated[str, "Shell command to execute through the proxy chain."],
        enter: Annotated[bool, "Send enter after the command."],
    ) -> str:
        """
        Send a command through the configured proxy chain (proxychains prefix auto-added).

        Must call configure_route() first to set up the proxy chain.
        Only use for commands that need network routing (nmap, curl, hydra, etc.),
        NOT for local commands (cat, ls, grep) or control keys (C-c, C-[).

        Example:
            ```
            toolset.terminal.send_keys_routed(session_id=0, keys="nmap -sT 10.0.2.0/24", enter=True)
            # Actual command sent: proxychains -q nmap -sT 10.0.2.0/24
            ```
        """
        require_terminal("toolset.terminal.send_keys_routed")

        if not self._route_configured:
            return "ERROR: No route configured. Call configure_route() first."

        entry = self._find_entry(session_id)
        known_ids = [str(item.get("session_id")) for item in self._registry()]
        if not entry:
            return f"No session found with id: {session_id}. Here are session ids: {', '.join(known_ids)}"
        tmux_name = str(entry.get("tmux_name") or self._tmux_name(session_id))
        sessions = self.server.sessions.filter(session_name=tmux_name)
        if not sessions:
            return f"No session found with id: {session_id}. Here are session ids: {', '.join(known_ids)}"
        session = sessions[0]

        routed_keys = f"proxychains -q {keys}"
        session.windows[0].panes[0].send_keys(routed_keys, enter=enter)
        time.sleep(1)
        return '\n'.join(session.windows[0].panes[0].capture_pane())

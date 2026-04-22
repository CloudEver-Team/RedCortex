"""Managed rem tunnel process lifecycle for sandbox agents."""

from __future__ import annotations

import json
import os
import secrets
import shutil
import signal
import socket
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from src.core.project_paths import PROJECT_ROOT


ALLOWED_TUNNEL_SCHEMES = {
    "tcp",
    "udp",
    "http",
    "h2",
    "ws",
    "wss",
    "streamhttp",
}
ALLOWED_BIND_HOSTS = {"127.0.0.1", "0.0.0.0", "localhost"}
DEFAULT_REM_PORT_MIN = int(os.getenv("REM_PORT_MIN", "18080") or "18080")
DEFAULT_REM_PORT_MAX = int(os.getenv("REM_PORT_MAX", "18999") or "18999")


@dataclass(frozen=True)
class RemProcess:
    tunnel_id: str
    task_id: str
    kind: str
    pid: int
    args: list[str]
    listen_url: str
    connect_url: str
    local_url: str
    remote_url: str
    secret: str
    log_path: str
    created_at: float
    ttl_seconds: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "tunnel_id": self.tunnel_id,
            "task_id": self.task_id,
            "kind": self.kind,
            "pid": self.pid,
            "args": self.args,
            "listen_url": self.listen_url,
            "connect_url": self.connect_url,
            "local_url": self.local_url,
            "remote_url": self.remote_url,
            "secret": self.secret,
            "log_path": self.log_path,
            "created_at": self.created_at,
            "ttl_seconds": self.ttl_seconds,
        }


class RemManager:
    """Start, inspect and stop rem subprocesses in a task-scoped registry."""

    def __init__(self, *, state_dir: str | Path | None = None) -> None:
        self.state_dir = Path(state_dir or PROJECT_ROOT / "data" / "rem").resolve()
        self.log_dir = self.state_dir / "logs"
        self.registry_path = self.state_dir / "registry.json"
        self._processes: dict[int, subprocess.Popen] = {}
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.log_dir.mkdir(parents=True, exist_ok=True)

    def _load_registry(self) -> list[dict[str, Any]]:
        if not self.registry_path.exists():
            return []
        try:
            payload = json.loads(self.registry_path.read_text(encoding="utf-8"))
        except Exception:
            return []
        return payload if isinstance(payload, list) else []

    def _save_registry(self, items: list[dict[str, Any]]) -> None:
        tmp = self.registry_path.with_name(f".{self.registry_path.name}.tmp-{os.getpid()}")
        tmp.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.registry_path)

    @staticmethod
    def _sanitize_token(value: str, default: str = "default") -> str:
        cleaned = "".join(ch if ch.isalnum() or ch in "._-" else "-" for ch in str(value or ""))
        return cleaned.strip(".-_") or default

    @staticmethod
    def _is_pid_alive(pid: int) -> bool:
        if pid <= 0:
            return False
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False

    def _cleanup_expired(self) -> None:
        now = time.time()
        for item in list(self._load_registry()):
            ttl = int(item.get("ttl_seconds") or 0)
            created = float(item.get("created_at") or 0.0)
            if ttl > 0 and created > 0 and now - created > ttl:
                self.stop(str(item.get("task_id") or ""), str(item.get("tunnel_id") or ""))

    def _rem_bin(self) -> str:
        candidates = [
            os.getenv("REM_BIN", "").strip(),
            str(PROJECT_ROOT / "bin" / "rem"),
            str(PROJECT_ROOT / "bin" / "rem_linux_amd64"),
            shutil.which("rem") or "",
        ]
        for candidate in candidates:
            if candidate and Path(candidate).is_file() and os.access(candidate, os.X_OK):
                return candidate
        raise FileNotFoundError(
            "rem binary not found. Install it to bin/rem or set REM_BIN. "
            "Example: scripts/install_rem.sh"
        )

    @staticmethod
    def _validate_tunnel_url(value: str, field_name: str) -> str:
        text = str(value or "").strip()
        parsed = urlparse(text)
        if parsed.scheme not in ALLOWED_TUNNEL_SCHEMES or not parsed.netloc:
            allowed = ", ".join(sorted(ALLOWED_TUNNEL_SCHEMES))
            raise ValueError(f"{field_name} must be a URL with scheme in {{{allowed}}}, got: {text!r}")
        return text

    @staticmethod
    def _validate_bind_host(value: str) -> str:
        text = str(value or "127.0.0.1").strip() or "127.0.0.1"
        if text not in ALLOWED_BIND_HOSTS:
            raise ValueError(f"bind_host must be one of {sorted(ALLOWED_BIND_HOSTS)}, got: {text!r}")
        return text

    @staticmethod
    def _validate_host(value: str, field_name: str) -> str:
        text = str(value or "").strip()
        if not text or any(ch.isspace() for ch in text):
            raise ValueError(f"{field_name} must be a non-empty host without whitespace")
        return text

    @staticmethod
    def _validate_port(value: int | str | None, *, allow_allocate: bool = True) -> int:
        if value in (None, "", 0, "0"):
            if allow_allocate:
                return 0
            raise ValueError("port is required")
        port = int(value)
        if not 1 <= port <= 65535:
            raise ValueError(f"invalid port: {port}")
        return port

    @staticmethod
    def _allocate_port(host: str = "127.0.0.1") -> int:
        # Prefer configured range, then kernel-assigned fallback.
        for _ in range(80):
            candidate = DEFAULT_REM_PORT_MIN + secrets.randbelow(
                max(1, DEFAULT_REM_PORT_MAX - DEFAULT_REM_PORT_MIN + 1)
            )
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                try:
                    sock.bind((host, candidate))
                except OSError:
                    continue
                return candidate
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind((host, 0))
            return int(sock.getsockname()[1])

    def _start(
        self,
        *,
        task_id: str,
        kind: str,
        args: list[str],
        listen_url: str = "",
        connect_url: str = "",
        local_url: str = "",
        remote_url: str = "",
        secret: str = "",
        ttl_seconds: int = 0,
    ) -> dict[str, Any]:
        self._cleanup_expired()
        normalized_task = self._sanitize_token(task_id)
        tunnel_id = f"rem-{kind}-{int(time.time())}-{secrets.token_hex(3)}"
        log_path = self.log_dir / f"{normalized_task}__{tunnel_id}.log"
        log_fp = log_path.open("ab")
        try:
            proc = subprocess.Popen(
                args,
                cwd=str(PROJECT_ROOT),
                stdout=log_fp,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        finally:
            log_fp.close()
        record = RemProcess(
            tunnel_id=tunnel_id,
            task_id=normalized_task,
            kind=kind,
            pid=int(proc.pid),
            args=args,
            listen_url=listen_url,
            connect_url=connect_url,
            local_url=local_url,
            remote_url=remote_url,
            secret=secret,
            log_path=str(log_path),
            created_at=time.time(),
            ttl_seconds=int(ttl_seconds or 0),
        ).to_dict()
        self._processes[int(proc.pid)] = proc
        registry = [item for item in self._load_registry() if item.get("tunnel_id") != tunnel_id]
        registry.append(record)
        self._save_registry(registry)
        return {**record, "running": True}

    def start_listener(
        self,
        *,
        task_id: str,
        listen_url: str = "",
        listen_host: str = "0.0.0.0",
        listen_port: int | str | None = None,
        transport: str = "tcp",
        secret: str = "",
        agent_name: str = "",
        ttl_seconds: int = 0,
    ) -> dict[str, Any]:
        rem_bin = self._rem_bin()
        if listen_url:
            listen = self._validate_tunnel_url(listen_url, "listen_url")
        else:
            scheme = str(transport or "tcp").strip().lower()
            if scheme not in ALLOWED_TUNNEL_SCHEMES:
                raise ValueError(f"transport must be one of {sorted(ALLOWED_TUNNEL_SCHEMES)}")
            host = self._validate_bind_host(listen_host or "0.0.0.0")
            port = self._validate_port(listen_port)
            if port == 0:
                port = self._allocate_port("127.0.0.1" if host == "localhost" else host)
            listen = f"{scheme}://{host}:{port}"
        shared_secret = str(secret or "").strip() or secrets.token_urlsafe(18)
        args = [rem_bin, "-s", listen, "-k", shared_secret]
        if agent_name:
            args.extend(["-a", self._sanitize_token(agent_name, "agent")])
        return self._start(
            task_id=task_id,
            kind="listener",
            args=args,
            listen_url=listen,
            secret=shared_secret,
            ttl_seconds=ttl_seconds,
        )

    def start_socks(
        self,
        *,
        task_id: str,
        connect_url: str,
        bind_host: str = "127.0.0.1",
        bind_port: int | str | None = None,
        remote: bool = False,
        secret: str = "",
        agent_name: str = "",
        ttl_seconds: int = 0,
    ) -> dict[str, Any]:
        rem_bin = self._rem_bin()
        connect = self._validate_tunnel_url(connect_url, "connect_url")
        host = self._validate_bind_host(bind_host)
        port = self._validate_port(bind_port)
        if port == 0:
            port = self._allocate_port("127.0.0.1" if host == "localhost" else host)
        serve = f"socks5://{host}:{port}"
        args = [rem_bin, "-c", connect]
        if secret:
            args.extend(["-k", str(secret)])
        if agent_name:
            args.extend(["-a", self._sanitize_token(agent_name, "agent")])
        args.extend(["-r" if remote else "-l", serve])
        return self._start(
            task_id=task_id,
            kind="socks",
            args=args,
            connect_url=connect,
            local_url="" if remote else serve,
            remote_url=serve if remote else "",
            secret=str(secret or ""),
            ttl_seconds=ttl_seconds,
        )

    def start_port_forward(
        self,
        *,
        task_id: str,
        connect_url: str,
        remote_host: str,
        remote_port: int | str,
        bind_host: str = "127.0.0.1",
        bind_port: int | str | None = None,
        reverse: bool = False,
        secret: str = "",
        agent_name: str = "",
        ttl_seconds: int = 0,
    ) -> dict[str, Any]:
        rem_bin = self._rem_bin()
        connect = self._validate_tunnel_url(connect_url, "connect_url")
        host = self._validate_bind_host(bind_host)
        port = self._validate_port(bind_port)
        if port == 0:
            port = self._allocate_port("127.0.0.1" if host == "localhost" else host)
        target_host = self._validate_host(remote_host, "remote_host")
        target_port = self._validate_port(remote_port, allow_allocate=False)
        local_serve = f"port://{host}:{port}"
        remote_serve = f"raw://{target_host}:{target_port}"
        args = [rem_bin, "-c", connect]
        if secret:
            args.extend(["-k", str(secret)])
        if agent_name:
            args.extend(["-a", self._sanitize_token(agent_name, "agent")])
        if reverse:
            args.extend(["-r", local_serve, "-l", remote_serve])
        else:
            args.extend(["-l", local_serve, "-r", remote_serve])
        return self._start(
            task_id=task_id,
            kind="port-forward",
            args=args,
            connect_url=connect,
            local_url=local_serve,
            remote_url=remote_serve,
            secret=str(secret or ""),
            ttl_seconds=ttl_seconds,
        )

    def status(self, task_id: str = "") -> dict[str, Any]:
        self._cleanup_expired()
        normalized_task = self._sanitize_token(task_id) if task_id else ""
        items: list[dict[str, Any]] = []
        for item in self._load_registry():
            if normalized_task and item.get("task_id") != normalized_task:
                continue
            pid = int(item.get("pid") or 0)
            running = self._is_pid_alive(pid)
            items.append({**item, "running": running})
        return {"tunnels": items, "count": len(items)}

    def stop(self, task_id: str, tunnel_id: str) -> dict[str, Any]:
        normalized_task = self._sanitize_token(task_id) if task_id else ""
        target_id = str(tunnel_id or "").strip()
        stopped: list[str] = []
        kept: list[dict[str, Any]] = []
        for item in self._load_registry():
            matches_task = not normalized_task or item.get("task_id") == normalized_task
            matches_id = item.get("tunnel_id") == target_id
            if matches_task and matches_id:
                self._terminate_pid(int(item.get("pid") or 0))
                stopped.append(str(item.get("tunnel_id") or ""))
            else:
                kept.append(item)
        self._save_registry(kept)
        return {"stopped": stopped, "count": len(stopped)}

    def stop_all(self, task_id: str = "") -> dict[str, Any]:
        normalized_task = self._sanitize_token(task_id) if task_id else ""
        stopped: list[str] = []
        kept: list[dict[str, Any]] = []
        for item in self._load_registry():
            if normalized_task and item.get("task_id") != normalized_task:
                kept.append(item)
                continue
            self._terminate_pid(int(item.get("pid") or 0))
            stopped.append(str(item.get("tunnel_id") or ""))
        self._save_registry(kept)
        return {"stopped": stopped, "count": len(stopped)}

    def _terminate_pid(self, pid: int) -> None:
        if pid <= 0:
            return
        proc = self._processes.pop(pid, None)
        try:
            os.killpg(pid, signal.SIGTERM)
        except ProcessLookupError:
            if proc is not None:
                try:
                    proc.wait(timeout=0)
                except Exception:
                    pass
            return
        except Exception:
            try:
                os.kill(pid, signal.SIGTERM)
            except Exception:
                return
        if proc is not None:
            try:
                proc.wait(timeout=3)
                return
            except subprocess.TimeoutExpired:
                pass
            except Exception:
                return
        deadline = time.time() + 3
        while time.time() < deadline:
            if not RemManager._is_pid_alive(pid):
                return
            time.sleep(0.1)
        try:
            os.killpg(pid, signal.SIGKILL)
        except Exception:
            try:
                os.kill(pid, signal.SIGKILL)
            except Exception:
                pass
        if proc is not None:
            try:
                proc.wait(timeout=1)
            except Exception:
                pass


REM_MANAGER = RemManager()

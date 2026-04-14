"""SandboxPool — 多容器沙箱池管理器（严格 1:1 隔离 + 排队等待）。

每个 run_id 分配一个独立容器，严格禁止共享。
当所有容器都忙时，新任务排队等待，容器释放后自动唤醒。

用法 (async):
    pool = SandboxPool.from_settings(SETTINGS)
    mcp_url = await pool.allocate("run-xxx")  # 排队等待空闲容器
    ...                                        # 任务执行
    pool.release("run-xxx")                    # 释放容器，唤醒队列

配置 (config.yml):
    sandbox:
      container: "mcp-sandbox"               # 默认单容器
      containers:                             # 多容器池
        - "mcp-sandbox-1"
        - "mcp-sandbox-2"
        - "mcp-sandbox-3"
      image: "tpt-kali-sandbox:latest"
      workdir: "/tmp/workspace"
      base_port: 8089
"""
from __future__ import annotations

import asyncio
import logging
import os
import subprocess
import threading
import time
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)


@dataclass
class SandboxSlot:
    """单个沙箱容器槽位。"""
    container_name: str
    port: int
    run_id: str = ""          # 空 = 空闲
    mcp_url: str = ""
    started: bool = False


class SandboxPool:
    """管理多个 Docker 容器的沙箱池。

    严格 1:1 隔离：每个任务独占一个容器，绝不共享。
    使用 asyncio.Semaphore 控制并发，容器满时任务自动排队。
    """

    def __init__(
        self,
        containers: list[str],
        *,
        image: str = "tpt-kali-sandbox:latest",
        base_port: int = 8089,
        workdir: str = "/root/tecent_penetration",
        project_root: str = "",
    ) -> None:
        self._lock = threading.Lock()
        self._image = image
        self._workdir = workdir
        self._project_root = project_root or os.getcwd()

        self._slots: list[SandboxSlot] = []
        for i, name in enumerate(containers):
            port = base_port + i
            self._slots.append(SandboxSlot(
                container_name=name,
                port=port,
                mcp_url=f"http://127.0.0.1:{port}/",
            ))

        self._default_mcp_url = self._slots[0].mcp_url if self._slots else ""

        # 信号量 = 容器数量，控制并发上限
        self._semaphore: asyncio.Semaphore | None = None
        # 队列统计
        self._waiting_count = 0

    def _get_semaphore(self) -> asyncio.Semaphore:
        """延迟创建信号量（必须在 event loop 中）。"""
        if self._semaphore is None:
            self._semaphore = asyncio.Semaphore(len(self._slots))
        return self._semaphore

    @classmethod
    def from_settings(cls, settings: Any) -> SandboxPool:
        """从 SETTINGS 对象构建沙箱池。"""
        sandbox_cfg = getattr(settings, '_yaml', {}).get('sandbox', {})
        if not isinstance(sandbox_cfg, dict):
            sandbox_cfg = {}

        containers_list = sandbox_cfg.get('containers', [])
        if not containers_list:
            single = sandbox_cfg.get('container', 'mcp-sandbox')
            containers_list = [single]

        image = sandbox_cfg.get('image', 'tpt-kali-sandbox:latest')
        base_port = int(sandbox_cfg.get('base_port', 8089))

        from src.core.project_paths import PROJECT_ROOT
        return cls(
            containers=containers_list,
            image=image,
            base_port=base_port,
            workdir="/root/tecent_penetration",
            project_root=str(PROJECT_ROOT),
        )

    @property
    def pool_size(self) -> int:
        return len(self._slots)

    @property
    def is_single_container(self) -> bool:
        return len(self._slots) <= 1

    @property
    def waiting_count(self) -> int:
        """当前排队等待容器的任务数。"""
        return self._waiting_count

    async def allocate(self, run_id: str) -> str:
        """为 run_id 分配独立容器，返回 mcp_base_url。

        严格 1:1 隔离：
        - 有空闲容器 → 立即分配
        - 无空闲容器 → 排队等待，直到有容器释放
        - 绝不共享容器
        """
        sem = self._get_semaphore()

        # 如果信号量已耗尽，记录排队
        if sem.locked():
            self._waiting_count += 1
            logger.info(
                "[sandbox-pool] 容器全忙，run %s 进入排队 (队列深度: %d)",
                run_id[:12], self._waiting_count
            )

        await sem.acquire()

        # 被唤醒，更新队列计数
        if self._waiting_count > 0:
            self._waiting_count -= 1

        # 在线程池中执行阻塞的 Docker 操作
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, self._allocate_sync, run_id)

    def _allocate_sync(self, run_id: str) -> str:
        """同步分配（在线程池中调用）。"""
        with self._lock:
            for slot in self._slots:
                if not slot.run_id:
                    slot.run_id = run_id
                    logger.info(
                        "[sandbox-pool] allocated %s (port %d) -> run %s",
                        slot.container_name, slot.port, run_id[:12]
                    )
                    self._ensure_container_running(slot)
                    return slot.mcp_url

        # 不应到达这里（信号量保证有空位）
        logger.error("[sandbox-pool] BUG: semaphore acquired but no free slot for %s", run_id[:12])
        return self._default_mcp_url

    def release(self, run_id: str) -> None:
        """释放 run_id 占用的容器，唤醒队列中的下一个任务。"""
        with self._lock:
            for slot in self._slots:
                if slot.run_id == run_id:
                    logger.info(
                        "[sandbox-pool] released %s <- run %s",
                        slot.container_name, run_id[:12]
                    )
                    slot.run_id = ""
                    # 释放信号量，唤醒排队的任务
                    sem = self._get_semaphore()
                    sem.release()
                    if self._waiting_count > 0:
                        logger.info(
                            "[sandbox-pool] 唤醒排队任务 (剩余队列: %d)",
                            self._waiting_count
                        )
                    return

        logger.warning("[sandbox-pool] release called for unknown run_id: %s", run_id[:12])

    def get_mcp_url(self, run_id: str) -> str:
        """获取 run_id 对应的 mcp_base_url。"""
        with self._lock:
            for slot in self._slots:
                if slot.run_id == run_id:
                    return slot.mcp_url
        return self._default_mcp_url

    def get_status(self) -> list[dict[str, Any]]:
        """返回所有槽位状态（供 API 查询）。"""
        with self._lock:
            return [
                {
                    "container": slot.container_name,
                    "port": slot.port,
                    "mcp_url": slot.mcp_url,
                    "run_id": slot.run_id or None,
                    "busy": bool(slot.run_id),
                    "started": slot.started,
                }
                for slot in self._slots
            ]

    def start_all(self) -> None:
        """启动所有容器并启动 MCP 服务。"""
        for slot in self._slots:
            self._ensure_container_running(slot)

    def stop_all(self) -> None:
        """停止所有池内容器。"""
        for slot in self._slots:
            self._stop_container(slot)

    # ── 内部方法 ──────────────────────────────────────────────

    def _ensure_container_running(self, slot: SandboxSlot) -> None:
        """确保容器在运行并且 MCP 服务已启动。"""
        if slot.started and self._is_container_running(slot.container_name):
            return

        try:
            # 检查是否已在运行
            if self._is_container_running(slot.container_name):
                # 容器在运行但 MCP 可能没启动
                self._start_mcp_in_container(slot)
                slot.started = True
                return

            # 移除旧容器
            subprocess.run(
                ["docker", "rm", "-f", slot.container_name],
                capture_output=True, timeout=10,
            )

            # 启动新容器（host 网络模式，Linux 原生 Docker）
            cmd = [
                "docker", "run", "-dit",
                "--name", slot.container_name,
                "--network", "host",
                "-v", f"{self._project_root}:{self._workdir}",
                "-e", f"PYTHONPATH={self._workdir}",
                "-e", f"MCP_PORT={slot.port}",
                self._image,
                "bash",
            ]
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
            if result.returncode != 0:
                logger.error(
                    "[sandbox-pool] failed to start container %s: %s",
                    slot.container_name, result.stderr.strip()
                )
                return

            # 安装依赖
            self._install_deps_in_container(slot)

            # 启动 MCP
            self._start_mcp_in_container(slot)

            slot.started = True
            logger.info(
                "[sandbox-pool] container %s started on port %d",
                slot.container_name, slot.port
            )

        except Exception as exc:
            logger.error(
                "[sandbox-pool] error starting container %s: %r",
                slot.container_name, exc
            )

    def _is_container_running(self, name: str) -> bool:
        """检查容器是否正在运行。"""
        try:
            result = subprocess.run(
                ["docker", "ps", "-q", "--filter", f"name=^{name}$"],
                capture_output=True, text=True, timeout=5,
            )
            return bool(result.stdout.strip())
        except Exception:
            return False

    def _install_deps_in_container(self, slot: SandboxSlot) -> None:
        """在容器内安装依赖。"""
        install_script = f"""
cd {self._workdir}
[[ -f /opt/venv/bin/activate ]] && source /opt/venv/bin/activate
pip install -r requirements.txt -q 2>/dev/null || python3 -m pip install -r requirements.txt -q
pip install -e ./toolset -q 2>/dev/null || python3 -m pip install -e ./toolset -q
pip install ipykernel -q 2>/dev/null || python3 -m pip install ipykernel -q
python3 -m ipykernel install --user --name python3 --display-name 'Python 3' 2>/dev/null || true
mkdir -p {self._workdir}/data/sandbox/kernels
"""
        try:
            subprocess.run(
                ["docker", "exec", slot.container_name, "bash", "-c", install_script],
                capture_output=True, text=True, timeout=120,
            )
        except Exception as exc:
            logger.warning(
                "[sandbox-pool] deps install failed for %s: %r",
                slot.container_name, exc
            )

    def _start_mcp_in_container(self, slot: SandboxSlot) -> None:
        """在容器内启动 MCP 服务。"""
        # 先检查 MCP 是否已在运行
        if self._is_mcp_healthy(slot):
            return

        start_script = f"""
cd {self._workdir}
[[ -f /opt/venv/bin/activate ]] && source /opt/venv/bin/activate
export PYTHONPATH={self._workdir}
nohup python3 service/python_executor_mcp.py --host 0.0.0.0 --port {slot.port} \
    > {self._workdir}/data/mcp_server_{slot.container_name}.log 2>&1 &
echo $! > {self._workdir}/data/mcp_server_{slot.container_name}.pid
"""
        try:
            subprocess.run(
                ["docker", "exec", "-d", slot.container_name, "bash", "-c", start_script],
                capture_output=True, text=True, timeout=10,
            )
            # 等待 MCP 启动
            for _ in range(6):
                time.sleep(1)
                if self._is_mcp_healthy(slot):
                    return
            logger.warning(
                "[sandbox-pool] MCP in %s may not have started properly",
                slot.container_name
            )
        except Exception as exc:
            logger.error(
                "[sandbox-pool] failed to start MCP in %s: %r",
                slot.container_name, exc
            )

    def _is_mcp_healthy(self, slot: SandboxSlot) -> bool:
        """检查 MCP 服务是否可达。"""
        try:
            result = subprocess.run(
                ["curl", "-s", "-o", "/dev/null", "-w", "%{http_code}",
                 f"http://127.0.0.1:{slot.port}/"],
                capture_output=True, text=True, timeout=3,
            )
            code = result.stdout.strip()
            return code in ("200", "404", "405")
        except Exception:
            return False

    def _stop_container(self, slot: SandboxSlot) -> None:
        """停止并移除容器。"""
        try:
            subprocess.run(
                ["docker", "stop", slot.container_name],
                capture_output=True, timeout=15,
            )
            subprocess.run(
                ["docker", "rm", slot.container_name],
                capture_output=True, timeout=10,
            )
            slot.started = False
            slot.run_id = ""
        except Exception as exc:
            logger.warning(
                "[sandbox-pool] error stopping %s: %r",
                slot.container_name, exc
            )

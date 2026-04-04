"""命令行入口：按轮次运行 SystemOrchestrator，直到漏洞利用阶段拿到 flag。"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from pathlib import Path

from src.core.orchestrator import SystemOrchestrator
from src.core.project_paths import DEFAULT_INPUT_DIR, PROJECT_ROOT

DEFAULT_PROJECT_ROOT = PROJECT_ROOT


def setup_logging(project_root: Path) -> logging.Logger:
    """初始化系统日志和 agent 输出日志，并返回当前模块 logger。"""
    log_dir = project_root / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    system_log_file = log_dir / "system.log"
    agent_output_log_file = log_dir / "agent_output.log"

    # root logger 同时写 system.log 和 stdout，便于 CLI 运行时直接观察流程进度。
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
        handlers=[
            logging.FileHandler(system_log_file, encoding="utf-8"),
            logging.StreamHandler(sys.stdout),
        ],
        force=True,
    )

    agent_output_logger = logging.getLogger("agent_output")
    agent_output_logger.handlers.clear()
    agent_output_logger.setLevel(logging.INFO)
    # agent 输出单独落到 agent_output.log，避免和系统流程日志混在一起重复打印。
    agent_output_logger.propagate = False

    agent_handler = logging.FileHandler(agent_output_log_file, encoding="utf-8")
    agent_handler.setFormatter(logging.Formatter("%(asctime)s - %(message)s"))
    agent_output_logger.addHandler(agent_handler)

    return logging.getLogger(__name__)


def build_parser() -> argparse.ArgumentParser:
    """构造 CLI 参数解析器：只接受目标 IP/IP:Port 和可选输入目录。"""
    parser = argparse.ArgumentParser(
        description="精简版多智能体工作流",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例:
  python3 main.py 192.168.1.10:8080
  python3 main.py 192.168.1.10
        """,
    )
    parser.add_argument(
        "target",
        type=str,
        help="初始输入，只支持目标机 ip 或 ip:port",
    )
    parser.add_argument(
        "--input-dir",
        type=str,
        default=str(DEFAULT_INPUT_DIR),
        help=f"输入目录（默认 {DEFAULT_INPUT_DIR}）",
    )
    return parser


async def run_workflow(input_dir: str, topology_input: str) -> int:
    """循环执行完整工作流；只要本轮未成功拿到 flag，就继续进入下一轮。"""
    logger = logging.getLogger(__name__)
    orchestrator = SystemOrchestrator(input_dir=input_dir)
    round_index = 0
    while True:
        round_index += 1
        logger.info("workflow_round_started=%s", round_index)
        result = await orchestrator.run(topology_input)
        logger.info("workflow_round_result=%s result=%s", round_index, result)
        # orchestrator.run() 只返回“本轮是否成功”，轮次控制放在 CLI/Web 入口层。
        if result.get("success"):
            return 0


def main() -> int:
    """解析参数、初始化日志，然后交给 asyncio 主循环执行工作流。"""
    args = build_parser().parse_args()
    setup_logging(DEFAULT_PROJECT_ROOT)
    target_input = args.target.strip()
    # 这里明确禁止把本地文件路径误传给 target，避免和 --input-dir 的职责混淆。
    if Path(target_input).exists():
        raise ValueError("不支持目标文件路径，请直接传目标机 ip 或 ip:port")
    input_dir = str(Path(args.input_dir).resolve())
    return asyncio.run(run_workflow(input_dir, target_input))


if __name__ == "__main__":
    raise SystemExit(main())

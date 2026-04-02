"""Main entry point for the simplified multi-agent workflow."""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from pathlib import Path

from src.core.orchestrator import SystemOrchestrator

DEFAULT_PROJECT_ROOT = Path("/opt/tecent_penetration_simple")
DEFAULT_INPUT_DIR = DEFAULT_PROJECT_ROOT / "src" / "file"


def setup_logging(project_root: Path) -> logging.Logger:
    log_dir = project_root / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    system_log_file = log_dir / "system.log"
    agent_output_log_file = log_dir / "agent_output.log"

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
    agent_output_logger.propagate = False

    agent_handler = logging.FileHandler(agent_output_log_file, encoding="utf-8")
    agent_handler.setFormatter(logging.Formatter("%(asctime)s - %(message)s"))
    agent_output_logger.addHandler(agent_handler)

    return logging.getLogger(__name__)


def build_parser() -> argparse.ArgumentParser:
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
        help="输入目录（默认 /opt/tecent_penetration_simple/src/file）",
    )
    return parser


async def run_workflow(input_dir: str, topology_input: str) -> int:
    logger = logging.getLogger(__name__)
    orchestrator = SystemOrchestrator(input_dir=input_dir)
    round_index = 0
    while True:
        round_index += 1
        logger.info("workflow_round_started=%s", round_index)
        result = await orchestrator.run(topology_input)
        logger.info("workflow_round_result=%s result=%s", round_index, result)
        if result.get("success"):
            return 0


def main() -> int:
    args = build_parser().parse_args()
    setup_logging(DEFAULT_PROJECT_ROOT)
    target_input = args.target.strip()
    if Path(target_input).exists():
        raise ValueError("不支持目标文件路径，请直接传目标机 ip 或 ip:port")
    input_dir = str(Path(args.input_dir).resolve())
    return asyncio.run(run_workflow(input_dir, target_input))


if __name__ == "__main__":
    raise SystemExit(main())

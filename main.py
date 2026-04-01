"""Main entry point for the simplified multi-agent workflow."""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from pathlib import Path

from src.core.orchestrator import SystemOrchestrator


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
  python3 main.py --topology-file src/file/topology/sample_topology.md
  SIMPLE_AGENT_MODE=mock python3 main.py --topology-file src/file/topology/sample_topology.md
        """,
    )
    parser.add_argument(
        "--topology-file",
        type=str,
        required=True,
        help="网络拓扑 Markdown 文件路径",
    )
    parser.add_argument(
        "--project-root",
        type=str,
        default="/opt/tecent_penetration_simple",
        help="项目根目录",
    )
    return parser


async def run_workflow(project_root: str, topology_file: str) -> int:
    logger = logging.getLogger(__name__)
    orchestrator = SystemOrchestrator(project_root=project_root)
    result = await orchestrator.run(topology_file)
    logger.info("workflow_result=%s", result)
    return 0 if result.get("success") else 1


def main() -> int:
    args = build_parser().parse_args()
    project_root = Path(args.project_root).resolve()
    setup_logging(project_root)
    topology_file = str(Path(args.topology_file).resolve())
    return asyncio.run(run_workflow(str(project_root), topology_file))


if __name__ == "__main__":
    raise SystemExit(main())

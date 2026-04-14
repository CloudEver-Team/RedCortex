#!/usr/bin/env python3
"""
Competition runner — 通过 HTTP API 启动 DecisionAgent 竞赛调度器。

配置通过项目根目录的 config.yml 传递（competition 节）。
命令行参数可覆盖 config.yml 中的值。

用法:
    # 按 config.yml 启动
    python scripts/run_competition.py

    # 查看状态
    python scripts/run_competition.py status

    # 停止
    python scripts/run_competition.py stop

前置条件: 必须先启动 Web 服务 (scripts/start_workflow.sh)
"""

import json
import sys
import time
from pathlib import Path

try:
    import requests
except ImportError:
    print("请安装 requests: pip install requests", file=sys.stderr)
    sys.exit(1)

try:
    import yaml
except ImportError:
    yaml = None  # type: ignore

# ── 配置读取 ──────────────────────────────────────────────────────

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_CONFIG_FILE = _PROJECT_ROOT / "config.yml"


def _load_config() -> dict:
    if not _CONFIG_FILE.exists():
        return {}
    try:
        if yaml:
            return yaml.safe_load(_CONFIG_FILE.read_text(encoding="utf-8")) or {}
        # fallback: 简易 key: value 解析（仅支持顶层标量）
        import re
        result: dict = {}
        for line in _CONFIG_FILE.read_text(encoding="utf-8").splitlines():
            m = re.match(r"^(\w+):\s*(.+)$", line.strip())
            if m:
                result[m.group(1)] = m.group(2).strip()
        return result
    except Exception as e:
        print(f"[warn] 读取 config.yml 失败: {e}", file=sys.stderr)
        return {}


_cfg = _load_config()
_comp = _cfg.get("competition") or {}
_web = _cfg.get("web") or {}

DEFAULT_BASE = f"http://127.0.0.1:{_web.get('port', 8088)}"
DEFAULT_ORDER = str(_comp.get("order", "easy_first"))
DEFAULT_TIMEOUT = int(_comp.get("challenge_timeout_min", 45))
DEFAULT_STALL_INTERVAL = 300
DEFAULT_STALL_STRIKES = 2


def start(args: argparse.Namespace) -> None:
    payload: dict = {
        "order": args.order,
        "challenge_timeout_min": args.timeout,
        "stall_check_interval_sec": args.stall_interval,
        "stall_max_strikes": args.stall_strikes,
    }
    if args.levels:
        payload["target_levels"] = args.levels  # e.g. "3,4"
    if args.workflow:
        payload["workflow"] = args.workflow
    if args.arena:
        payload["arena"] = args.arena

    url = f"{args.base}/api/decision/start"
    print(f"[start] POST {url}")
    print(f"[start] payload: {json.dumps(payload, ensure_ascii=False)}")

    resp = requests.post(url, json=payload, timeout=30)
    if resp.status_code == 409:
        print("[warn] 竞赛调度器已在运行")
        status(args)
        return
    resp.raise_for_status()
    data = resp.json()
    print(f"[ok] 调度器已启动")
    print(json.dumps(data, indent=2, ensure_ascii=False))

    if args.follow:
        print("\n[follow] 持续监控中 (Ctrl+C 退出)...")
        _follow(args)


def status(args: argparse.Namespace) -> None:
    url = f"{args.base}/api/decision/status"
    resp = requests.get(url, timeout=10)
    if resp.status_code == 404:
        print("[info] 没有运行中的竞赛调度器")
        return
    resp.raise_for_status()
    print(json.dumps(resp.json(), indent=2, ensure_ascii=False))


def stop(args: argparse.Namespace) -> None:
    url = f"{args.base}/api/decision/stop"
    resp = requests.post(url, timeout=10)
    if resp.status_code == 404:
        print("[info] 没有运行中的竞赛调度器")
        return
    resp.raise_for_status()
    print("[ok] 已发送停止信号")
    print(json.dumps(resp.json(), indent=2, ensure_ascii=False))


def _follow(args: argparse.Namespace) -> None:
    """定期打印状态，直到调度器结束。"""
    url = f"{args.base}/api/decision/status"
    last_challenge = ""
    try:
        while True:
            try:
                resp = requests.get(url, timeout=10)
                if resp.status_code == 404:
                    print("[done] 调度器已停止")
                    break
                data = resp.json().get("decision", {})
                running = data.get("is_running", False)
                current = data.get("current_challenge", "")
                total = data.get("total_challenges", 0)
                done = data.get("completed_challenges", 0)
                solved = data.get("solved_challenges", 0)

                if current != last_challenge:
                    print(f"\n[{done}/{total}] 当前: {current}  已解: {solved}")
                    last_challenge = current

                if not running:
                    print(f"\n[done] 调度器已结束. 总计: {total}, 完成: {done}, 解出: {solved}")
                    break
            except requests.RequestException as e:
                print(f"[error] {e}")

            time.sleep(30)
    except KeyboardInterrupt:
        print("\n[info] 已停止监控 (调度器仍在运行)")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Competition runner — 启动/监控/停止 DecisionAgent 竞赛调度器",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--base", default=DEFAULT_BASE,
                        help=f"Web 服务地址 (默认: {DEFAULT_BASE})")

    sub = parser.add_subparsers(dest="cmd")

    # start
    p_start = sub.add_parser("start", help="启动竞赛调度器")
    p_start.add_argument("--levels", type=str, default="",
                         help="目标赛区 (逗号分隔, 如 3,4)")
    p_start.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT,
                         help=f"每题超时分钟 (默认: {DEFAULT_TIMEOUT}, 来自 config.yml)")
    p_start.add_argument("--order", default=DEFAULT_ORDER,
                         choices=["easy_first", "hard_first", "score_first"],
                         help=f"做题顺序 (默认: {DEFAULT_ORDER}, 来自 config.yml)")
    p_start.add_argument("--stall-interval", type=int, default=300,
                         help="停滞检测间隔秒数 (默认: 300)")
    p_start.add_argument("--stall-strikes", type=int, default=2,
                         help="连续无进展次数触发跳题 (默认: 2)")
    p_start.add_argument("--workflow", default="",
                         help="工作流 ID")
    p_start.add_argument("--arena", default="",
                         help="Arena ID")
    p_start.add_argument("--follow", "-f", action="store_true",
                         help="启动后持续监控")
    p_start.set_defaults(func=start)

    # status
    p_status = sub.add_parser("status", help="查看调度器状态")
    p_status.set_defaults(func=status)

    # stop
    p_stop = sub.add_parser("stop", help="停止调度器")
    p_stop.set_defaults(func=stop)

    args = parser.parse_args()
    if not args.cmd:
        # 默认行为：按 config.yml 启动竞赛
        args.cmd = "start"
        args.levels = ""
        args.timeout = DEFAULT_TIMEOUT
        args.order = DEFAULT_ORDER
        args.stall_interval = DEFAULT_STALL_INTERVAL
        args.stall_strikes = DEFAULT_STALL_STRIKES
        args.workflow = ""
        args.arena = ""
        args.follow = True
        start(args)
    else:
        args.func(args)


if __name__ == "__main__":
    main()

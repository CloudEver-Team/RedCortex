"""统一配置入口：集中从项目根 .env 读取模型、MCP 和 Agent 执行参数。"""

from __future__ import annotations

import os

from dotenv import load_dotenv

from src.core.project_paths import PROJECT_ROOT


def load_project_env() -> None:
    """只加载当前项目根目录下这一份 .env，避免多份配置文件互相覆盖。"""
    env_file = PROJECT_ROOT / ".env"
    if env_file.is_file():
        load_dotenv(env_file)


def _read_int_env(name: str, default_value: int) -> int:
    """读取整数型环境变量；缺失、为空或格式非法时回退到默认值。"""
    raw_value = os.getenv(name, "").strip()
    if not raw_value:
        return default_value
    try:
        return int(raw_value)
    except ValueError:
        return default_value


def _bootstrap_anthropic_compat_env() -> None:
    """如果只配置了 DEEPSEEK_API_KEY，就自动补齐 Anthropic 兼容环境变量。"""
    deepseek_api_key = os.getenv("DEEPSEEK_API_KEY", "").strip()
    if not deepseek_api_key:
        return

    if not os.getenv("ANTHROPIC_BASE_URL", "").strip():
        os.environ["ANTHROPIC_BASE_URL"] = "https://api.deepseek.com/anthropic"
    if not os.getenv("ANTHROPIC_AUTH_TOKEN", "").strip():
        os.environ["ANTHROPIC_AUTH_TOKEN"] = deepseek_api_key
    if not os.getenv("ANTHROPIC_MODEL", "").strip():
        os.environ["ANTHROPIC_MODEL"] = "deepseek-chat"


# 模块 import 时只做一次配置加载，后续各 agent 直接复用这里的常量。
load_project_env()
_bootstrap_anthropic_compat_env()

DEFAULT_MODEL ="deepseek-reasoner" #@os.getenv("ANTHROPIC_MODEL", "deepseek-chat").strip() or "deepseek-chat"
DEFAULT_MAX_TURNS = _read_int_env("AGENT_MAX_TURNS", 50)

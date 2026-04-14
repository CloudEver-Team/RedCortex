"""SSTI strategy guidance."""

from __future__ import annotations

from src.strategies.base import StrategySpec


SSTI_STRATEGY = StrategySpec(
    strategy_id="ssti_basic",
    title="Basic SSTI",
    instructions=(
        "固定步骤:\n"
        "1. 先做模板指纹识别与算术表达式探测。\n"
        "2. 识别分隔符、回显上下文和过滤规则。\n"
        "3. 成立后再做对象访问、文件读取或命令执行升级。\n"
        "4. 保留每一步 payload 与结果差异，不要跨步跳验证。"
    ),
)

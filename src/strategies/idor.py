"""IDOR/BOLA strategy guidance."""

from __future__ import annotations

from src.strategies.base import StrategySpec


IDOR_STRATEGY = StrategySpec(
    strategy_id="idor_matrix",
    title="IDOR Matrix",
    instructions=(
        "固定步骤:\n"
        "1. 先识别对象 ID、用户 ID、订单 ID 等可枚举标识。\n"
        "2. 构造授权会话与未授权/低权限会话对照组。\n"
        "3. 仅替换对象标识，不同时改变多项变量。\n"
        "4. 对比状态码、响应体、字段内容和敏感数据差异。\n"
        "5. 保留成功与失败样本，确认越权边界。"
    ),
)

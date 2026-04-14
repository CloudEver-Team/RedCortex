"""Reflected XSS strategy guidance."""

from __future__ import annotations

from src.strategies.base import StrategySpec


XSS_STRATEGY = StrategySpec(
    strategy_id="xss_reflected",
    title="Reflected XSS",
    instructions=(
        "固定步骤:\n"
        "1. 先建立基线请求并记录正常响应。\n"
        "2. 选取最小 seed payload 验证参数反射和上下文。\n"
        "3. 若无直接执行，基于过滤位置做一次有根据的 payload 变形。\n"
        "4. 比较 payload 前后差异，保留可复现请求、关键响应差异和执行证据。\n"
        "5. 只有在能够稳定复现时才确认漏洞。"
    ),
)

"""Strategy registry for mapping plan tasks to fixed exploit playbooks."""

from __future__ import annotations

from typing import Any

from src.strategies.base import StrategySpec
from src.strategies.idor import IDOR_STRATEGY
from src.strategies.ssti import SSTI_STRATEGY
from src.strategies.upload import UPLOAD_STRATEGY
from src.strategies.xss import XSS_STRATEGY


STRATEGIES: dict[str, StrategySpec] = {
    XSS_STRATEGY.strategy_id: XSS_STRATEGY,
    IDOR_STRATEGY.strategy_id: IDOR_STRATEGY,
    UPLOAD_STRATEGY.strategy_id: UPLOAD_STRATEGY,
    SSTI_STRATEGY.strategy_id: SSTI_STRATEGY,
}


def infer_strategy(task_description: str, *, stage: str = "exploit") -> str:
    text = str(task_description or "").lower()
    if "xss" in text:
        return XSS_STRATEGY.strategy_id
    if "idor" in text or "bola" in text or "越权" in text:
        return IDOR_STRATEGY.strategy_id
    if "upload" in text or "文件上传" in text:
        return UPLOAD_STRATEGY.strategy_id
    if "ssti" in text or "模板注入" in text or "{{" in text:
        return SSTI_STRATEGY.strategy_id
    return "" if stage == "recon" else IDOR_STRATEGY.strategy_id


def render_strategy_instructions(task: dict[str, Any]) -> str:
    strategy_id = str(task.get("strategy") or "").strip() or infer_strategy(
        str(task.get("description") or ""),
        stage=str(task.get("stage") or "exploit"),
    )
    if not strategy_id or strategy_id not in STRATEGIES:
        return ""
    spec = STRATEGIES[strategy_id]
    return f"[Strategy: {spec.title}]\n{spec.instructions}"

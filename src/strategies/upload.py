"""Upload-chain strategy guidance."""

from __future__ import annotations

from src.strategies.base import StrategySpec


UPLOAD_STRATEGY = StrategySpec(
    strategy_id="upload_chain",
    title="Upload Chain",
    instructions=(
        "固定步骤:\n"
        "1. 先确认允许的扩展名、MIME、返回路径与访问路径。\n"
        "2. 小步测试文件类型、文件名、双扩展和路径回显。\n"
        "3. 若出现文件包含或模板渲染链路，验证能否与上传结果串联。\n"
        "4. 保留上传响应、访问响应和实际执行/读取证据。"
    ),
)

"""Shared knowledge-base guidance text for sandbox workers and planners."""

from __future__ import annotations

from functools import lru_cache

from src.core.registry.arena_profiles import (
    get_arena_allowed_knowledge_sources,
    get_arena_knowledge_defaults,
    get_arena_knowledge_policy,
    get_arena_preferred_kali_tools,
    normalize_arena_id,
)
from src.core.knowledge.search import SOURCE_REGISTRY, list_knowledge_sources

ROLE_TIMING_HINTS = {
    "recon_main": [
        "- 先补基础事实，再查知识库。",
        "- 只有在动作选择困难或需要协议/检查单细节时才查。",
    ],
    "recon_worker": [
        "- 先做最低成本取证，再查知识库。",
        "- 只有在参数、协议字段、检查点或扩展项不明确时才查。",
    ],
    "exploit_main": [
        "- 入口和前提已经清楚时直接执行，不查知识库。",
        "- 只有在多条路径竞争、首次失败或绕过方式不明确时才查。",
    ],
    "exploit_worker": [
        "- 先做最小闭环验证，再查知识库。",
        "- 只有在 payload、编码、协议选项或绕过方式不明确时才查。",
    ],
    "path_planner": [
        "- 只有在候选链路难分优先级或需要替代路线时才查。",
        "- 最优路径已明确时直接输出规划。",
    ],
}


@lru_cache(maxsize=1)
def _source_doc_counts() -> dict[str, int]:
    return {
        str(item.get("source_id")): int(item.get("doc_count") or 0)
        for item in list_knowledge_sources()
    }


def _build_source_inventory_lines() -> list[str]:
    counts = _source_doc_counts()
    lines = [f"- 本地知识库：`ht` {counts.get('ht', 0)}，`patt` {counts.get('patt', 0)}，`skill` {counts.get('skill', 0)}。"]
    if counts.get("hth", 0) > 0:
        lines.append(f"- `hth` {counts['hth']}，适合 Web/SRC hunting。")
    else:
        lines.append("- `hth` 当前为 0，不要默认查它。")
    return lines


def _format_source_labels(source_ids: tuple[str, ...]) -> str:
    return "、".join(
        f"`{source_id}`"
        for source_id in source_ids
        if source_id in SOURCE_REGISTRY
    )


def _build_source_selection_lines(arena_id: str = "") -> list[str]:
    normalized_arena = normalize_arena_id(arena_id or "")
    default_sources = tuple(
        source_id
        for source_id in get_arena_knowledge_defaults(normalized_arena)
        if source_id in SOURCE_REGISTRY
    )
    allowed_sources = tuple(
        source_id
        for source_id in get_arena_allowed_knowledge_sources(normalized_arena)
        if source_id in SOURCE_REGISTRY
    )
    policy = get_arena_knowledge_policy(normalized_arena)
    lines = [
        "- 默认只选 1 个来源，不够再加第 2 个。",
        "- Web/API payload 与绕过优先 `patt`，结构化步骤优先 `skill`。",
        "- 网络、系统、AD、云、容器、协议细节优先 `ht`。",
    ]
    if default_sources:
        lines.append(f"- 当前模式默认来源：{_format_source_labels(default_sources)}。")
    if allowed_sources:
        lines.append(f"- 当前模式允许来源：{_format_source_labels(allowed_sources)}。")
    if policy == "targeted_cve_only":
        lines.append("- 当前任务偏组件 / 云 / AI 场景：未确认组件、版本或控制面前，不要查知识库。")
    elif policy in {"path_only", "identity_graph_only"}:
        lines.append("- 当前任务强调攻击链一致性：知识库只能补当前链路的下一步，不允许发散检索。")
    else:
        lines.append("- 当前任务强调最小闭环：优先靠真实响应取证，知识库只补 payload 和检查点。")
    return lines


def _build_budget_lines(arena_id: str = "") -> list[str]:
    normalized_arena = normalize_arena_id(arena_id or "")
    preferred_tools = tuple(item for item in get_arena_preferred_kali_tools(normalized_arena) if item)
    if not preferred_tools:
        return ["- 如果基础 HTTP / 终端动作已经足够，不要为了形式感切换更多工具。"]
    return [
        f"- 当前模式优先工具：{', '.join(preferred_tools)}。",
        "- 工具池扩张不等于能力提升；优先复用少量高确定性的基础工具。",
        "- `execute_code` 只是工具编排入口，不要把它当作困难渗透场景下的默认补偿方案。",
    ]


def _build_query_lines() -> list[str]:
    return [
        "- `query` 写具体技术问题，不要只写目标地址。",
        "- `task_context` 写已知证据、失败现象和当前验证点。",
        "- 避免重复检索；只有拿到新证据或当前来源不够时再查。",
        "- 知识库只能提供方法，不能当目标事实证据。",
        "- 检索结果如果和当前证据链不一致，优先相信现场证据，不要被传统 RAG 结果带偏。",
        "- Flag 必须来自真实回显、文件、命令输出或明确接口返回；不要臆测 flag 格式。",
    ]


def build_knowledge_tool_guidance(role: str = "recon_worker", arena_id: str = "") -> str:
    """返回统一知识库使用说明，按角色补充检索时机。"""
    timing_lines = ROLE_TIMING_HINTS.get(role) or ROLE_TIMING_HINTS["recon_worker"]
    lines = [
        "知识库直接调用 `mcp__sandbox__knowledge_search(...)`，不要通过 `execute_code` 再包一层。",
        "来源必须显式指定：`ht`、`hth`、`patt`、`skill`。",
        "知识库只补方法、payload、协议细节和排障思路，不替代取证。",
        *_build_source_inventory_lines(),
        *timing_lines,
        *_build_source_selection_lines(arena_id),
        *_build_budget_lines(arena_id),
        *_build_query_lines(),
    ]
    return "\n".join(lines)

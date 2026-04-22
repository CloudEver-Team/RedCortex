"""当前多智能体工作流的 JSON 解析、落盘字段归一化和路径规划入口。"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any, Dict, Iterable, List

from src.core.orchestration.plan import Plan, validate_planner_plan_payload

logger = logging.getLogger(__name__)


def _coerce_json_root(data: Any) -> Dict[str, Any]:
    return data if isinstance(data, dict) else {"data": data}


def _strip_json_code_fence(text: str) -> str:
    stripped = text.strip()
    fence_match = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", stripped, flags=re.DOTALL)
    if not fence_match:
        return stripped
    return fence_match.group(1).strip()


def _repair_json_fragment(fragment: str) -> str:
    """修复常见的 LLM JSON 小错误：缺失闭合括号、闭合顺序错位、尾逗号。"""
    text = str(fragment or "").strip()
    if not text:
        return text

    repaired: list[str] = []
    expected_closers: list[str] = []
    in_string = False
    escaped = False

    for char in text:
        if in_string:
            repaired.append(char)
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue

        if char == '"':
            in_string = True
            repaired.append(char)
            continue
        if char == "{":
            expected_closers.append("}")
            repaired.append(char)
            continue
        if char == "[":
            expected_closers.append("]")
            repaired.append(char)
            continue
        if char in {"}", "]"}:
            if expected_closers and expected_closers[-1] == char:
                expected_closers.pop()
                repaired.append(char)
                continue
            if char in expected_closers:
                while expected_closers and expected_closers[-1] != char:
                    repaired.append(expected_closers.pop())
                if expected_closers and expected_closers[-1] == char:
                    expected_closers.pop()
                    repaired.append(char)
                continue
            continue
        repaired.append(char)

    while expected_closers:
        repaired.append(expected_closers.pop())

    return re.sub(r",(\s*[}\]])", r"\1", "".join(repaired))


def _try_parse_json_fragment(fragment: str) -> Dict[str, Any] | None:
    candidate = str(fragment or "").strip()
    if not candidate:
        return None
    for payload in (candidate, _repair_json_fragment(candidate)):
        try:
            return _coerce_json_root(json.loads(payload))
        except json.JSONDecodeError:
            continue
    return None


def parse_json_response(response_text: str) -> Dict[str, Any]:
    """尽量从 agent 文本输出里解析 JSON 对象；解析失败返回空 dict 交给上层兜底。"""
    text = str(response_text or "").strip()
    if not text:
        return {}

    candidates: list[str] = []
    for base in (text, _strip_json_code_fence(text)):
        base = str(base or "").strip()
        if not base or base in candidates:
            continue
        candidates.append(base)

        start_positions = [pos for pos in (base.find("{"), base.find("[")) if pos >= 0]
        if not start_positions:
            continue
        start = min(start_positions)
        end_positions = [pos for pos in (base.rfind("}"), base.rfind("]")) if pos >= start]
        if end_positions:
            candidates.append(base[start : max(end_positions) + 1])
        else:
            candidates.append(base[start:])

    for candidate in candidates:
        parsed = _try_parse_json_fragment(candidate)
        if parsed is not None:
            return parsed
    return {}


def _to_string_list(value: Any) -> List[str]:
    """把字符串或字符串列表统一清洗成去空、去重、保序的字符串列表。"""
    if isinstance(value, str):
        stripped = value.strip()
        return [stripped] if stripped else []
    if not isinstance(value, list):
        return []
    result: List[str] = []
    seen = set()
    for item in value:
        text = str(item).strip()
        if text and text not in seen:
            seen.add(text)
            result.append(text)
    return result


def _join_prompt_sections(*sections: str) -> str:
    return "\n\n".join(section.strip() for section in sections if str(section or "").strip())


def _build_planner_correction_prompt(issues: list[str], allowed_owner_names: Iterable[str] | None) -> str:
    allowed_names = [str(item or "").strip() for item in (allowed_owner_names or []) if str(item or "").strip()]
    allowed_text = "\n".join(f"- {name}" for name in allowed_names)
    sections = [
        "[上一次 planner 输出存在结构化格式问题]",
        "\n".join(f"- {issue}" for issue in issues),
        "[必须修正]",
        "\n".join([
            "- 不要解释原因，不要输出 Markdown，只返回一个完整合法 JSON 对象。",
            "- `plan.goal` 必须是非空字符串。",
            "- `plan.tasks` 必须是非空数组，不能依赖系统自动生成兜底任务。",
            "- 每个 task 必须包含 `id`、`stage`、`owner`、`description`。",
            "- `stage` 只能是 `recon` 或 `exploit`。",
            "- `owner` 必须使用允许的 agent 名称，系统不会根据描述自动改写 owner。",
            "- `description` 必须写清目标、测试点、已知信息和成功标志。",
        ]),
    ]
    if allowed_text:
        sections.extend(["[允许的 owner agent 名称]", allowed_text])
    return _join_prompt_sections(*sections)


def normalize_save_payload(response: Dict[str, Any]) -> Dict[str, Any]:
    """把当前工作流的 save_to_topology/save_to_nodes 输出整理成标准结构。"""
    save_to_topology = _to_string_list(response.get("save_to_topology"))

    raw_node_updates = response.get("save_to_nodes") or []
    if isinstance(raw_node_updates, dict):
        raw_node_updates = [raw_node_updates]
    save_to_nodes: List[Dict[str, Any]] = []
    if isinstance(raw_node_updates, list):
        for item in raw_node_updates:
            if not isinstance(item, dict):
                continue
            node_id = str(item.get("node_id", "")).strip()
            if not node_id:
                continue
            confirmed_assets = item.get("confirmed_assets", [])
            confirmed_vulns = item.get("confirmed_vulns", [])
            exploitation_results = item.get("exploitation_results", [])
            save_to_nodes.append({
                "node_id": node_id,
                "confirmed_assets": _to_string_list(confirmed_assets),
                "confirmed_vulns": _to_string_list(confirmed_vulns),
                "exploitation_results": _to_string_list(exploitation_results),
            })

    return {
        "save_to_topology": save_to_topology,
        "save_to_nodes": save_to_nodes,
    }


async def run_path_planning(
    path_planner: Any,
    analysis_context: str,
    planning_context: str = "",
    *,
    allowed_owner_names: Iterable[str] | None = None,
    retry_delay_seconds: float = 2.0,
) -> Dict[str, Any]:
    """执行单轮路径规划，并只返回 topology/node 两类可落盘内容。"""
    base_prompt = _join_prompt_sections(
        "[当前全局渗透上下文]",
        analysis_context,
        planning_context,
    )
    prompt = base_prompt
    while True:
        try:
            response = parse_json_response(await path_planner.run(prompt))
        except Exception:
            logger.warning("LLM call failed in path planning, asking planner again...", exc_info=True)
            await asyncio.sleep(max(0.0, float(retry_delay_seconds)))
            continue
        if not response:
            logger.warning("LLM returned empty response in path planning; asking planner to correct the output...")
            prompt = _join_prompt_sections(
                base_prompt,
                _build_planner_correction_prompt(
                    ["没有解析到合法 JSON；请按要求重新输出完整 JSON。"],
                    allowed_owner_names,
                ),
            )
            await asyncio.sleep(max(0.0, float(retry_delay_seconds)))
            continue
        raw_plan = response.get("plan")
        issues = validate_planner_plan_payload(raw_plan, allowed_owner_names=allowed_owner_names)
        if issues:
            logger.warning("Planner returned invalid plan schema: %s", "; ".join(issues))
            prompt = _join_prompt_sections(
                base_prompt,
                _build_planner_correction_prompt(issues, allowed_owner_names),
            )
            await asyncio.sleep(max(0.0, float(retry_delay_seconds)))
            continue
        break
    result = normalize_save_payload(response)
    raw_plan = response.get("plan")
    plan_payload = Plan.from_dict(raw_plan or {}).to_dict()
    return {
        "save_to_topology": result.get("save_to_topology", []),
        "save_to_nodes": result.get("save_to_nodes", []),
        "plan": plan_payload,
        "planner_response": response,
    }

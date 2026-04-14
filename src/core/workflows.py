"""各阶段 agent 的调度胶水层：负责拼 prompt、解析 JSON、归一化落盘字段和循环编排。"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List

from src.core.plan_ir import Plan
from src.core.run_events import emit_workflow_progress, wait_if_run_paused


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


def _stringify_content(value: Any) -> str:
    """把 worker 结果转成 prompt 友好的文本，优先保留 JSON 缩进结构。"""
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False, indent=2, default=str)
    except TypeError:
        return str(value)


def _first_non_empty(*values: Any) -> Any:
    for value in values:
        if value:
            return value
    return ""


def _join_prompt_sections(*sections: str) -> str:
    return "\n\n".join(section.strip() for section in sections if str(section or "").strip())


async def _run_main_agent(agent: Any, prompt: str) -> Dict[str, Any]:
    await wait_if_run_paused()
    emit_workflow_progress("node_started", agent_name=agent.agent_name)
    try:
        response = parse_json_response(await agent.run(prompt))
    except Exception:
        emit_workflow_progress("node_completed", agent_name=agent.agent_name, data={"status": "error"})
        raise
    emit_workflow_progress("node_completed", agent_name=agent.agent_name, data={"status": "done"})
    return response


def _normalize_dispatch_payload(response: Dict[str, Any], *, default_worker_name: str = "") -> Dict[str, List[str]]:
    worker_agent_names = _to_string_list(
        _first_non_empty(
            response.get("worker_agent_names"),
            response.get("subagent_names"),
            response.get("worker_agent_name"),
            response.get("subagent_name"),
        )
    )[:1]
    worker_task_descriptions = _to_string_list(
        _first_non_empty(
            response.get("worker_task_descriptions"),
            response.get("task_descriptions"),
            response.get("worker_task_description"),
            response.get("task_description"),
        )
    )[:1]
    if worker_task_descriptions and not worker_agent_names and default_worker_name:
        worker_agent_names = [default_worker_name]
    return {
        "worker_agent_names": worker_agent_names,
        "worker_task_descriptions": worker_task_descriptions,
    }


def _normalize_main_decision(response: Dict[str, Any], *, stage: str) -> str:
    decision = str(response.get("decision", "")).strip().lower()
    if stage == "exploit" and decision == "plan":
        return "collect"
    if decision in {"collect", "save"}:
        return decision
    return ""


def _build_main_prompt(
    analysis_context: str,
    worker_results: List[Dict[str, Any]],
    *,
    stage: str,
) -> str:
    if stage == "exploit":
        worker_title = "[已有漏洞利用子agent结果]"
    else:
        worker_title = "[已有信息收集子agent结果]"
    return _join_prompt_sections(
        "[当前全局渗透上下文]",
        analysis_context,
        worker_title,
        _stringify_content(worker_results),
    )


def _normalize_main_payload(
    response: Dict[str, Any],
    *,
    stage: str,
    default_worker_name: str,
) -> Dict[str, Any]:
    decision = _normalize_main_decision(response, stage=stage)
    save_payload = normalize_save_payload(response)
    dispatch_payload = _normalize_dispatch_payload(response, default_worker_name=default_worker_name)
    flag = response.get("flag", "")
    if not isinstance(flag, str):
        flag = ""
    has_save_content = bool(save_payload["topology_updates"] or save_payload["node_updates"] or flag.strip())
    has_worker_task = bool(
        dispatch_payload["worker_agent_names"] and dispatch_payload["worker_task_descriptions"]
    )

    if not decision:
        if has_save_content and not has_worker_task:
            decision = "save"
        elif has_worker_task and not has_save_content:
            decision = "collect"

    if has_save_content and has_worker_task:
        raise ValueError("main agent returned both save payload and worker task in the same round")
    if decision == "save" and has_worker_task:
        raise ValueError("decision=save but worker task is not empty")
    if decision == "collect" and has_save_content:
        raise ValueError("decision=collect but save payload is not empty")
    if decision == "collect" and not has_worker_task:
        raise ValueError("decision=collect but worker task is empty")
    if decision == "save" and not has_save_content:
        raise ValueError("decision=save but save payload is empty")
    if decision not in {"collect", "save"}:
        raise ValueError("main agent must return decision=collect|save (exploit also accepts plan)")

    return {
        "decision": decision,
        "save_to_topology": save_payload["topology_updates"],
        "save_to_nodes": save_payload["node_updates"],
        "worker_agent_names": dispatch_payload["worker_agent_names"],
        "worker_task_descriptions": dispatch_payload["worker_task_descriptions"],
        "flag": flag.strip(),
    }


def normalize_save_payload(response: Dict[str, Any]) -> Dict[str, Any]:
    """兼容多种历史字段名，把 topology/node 写回内容统一整理成标准结构。

    新格式 save_to_nodes 支持三分区（confirmed_assets/confirmed_vulns/exploitation_results），
    同时兼容旧格式的 content 字段。
    """
    topology_updates = _to_string_list(
        response.get("save_to_topology")
        or response.get("topology_updates")
        or response.get("topology_save_contents")
    )

    raw_node_updates = response.get("save_to_nodes") or response.get("node_updates") or []
    if isinstance(raw_node_updates, dict):
        raw_node_updates = [raw_node_updates]
    node_updates: List[Dict[str, Any]] = []
    if isinstance(raw_node_updates, list):
        for item in raw_node_updates:
            if not isinstance(item, dict):
                continue
            node_id = str(item.get("node_id", "")).strip()
            if not node_id:
                continue
            # New structured format
            confirmed_assets = item.get("confirmed_assets", [])
            confirmed_vulns = item.get("confirmed_vulns", [])
            exploitation_results = item.get("exploitation_results", [])
            if confirmed_assets or confirmed_vulns or exploitation_results:
                node_updates.append({
                    "node_id": node_id,
                    "confirmed_assets": _to_string_list(confirmed_assets),
                    "confirmed_vulns": _to_string_list(confirmed_vulns),
                    "exploitation_results": _to_string_list(exploitation_results),
                })
            else:
                # Legacy format fallback
                content = str(item.get("content", "")).strip()
                if content:
                    node_updates.append({"node_id": node_id, "content": content})

    return {
        "topology_updates": topology_updates,
        "node_updates": node_updates,
    }


async def run_information_gathering_group(
    main_agent: Any,
    explorer_worker: Any,
    analysis_context: str,
) -> Dict[str, Any]:
    """执行信息收集循环：主 agent 要么继续派子任务，要么直接保存结束。"""
    worker_results: List[Dict[str, Any]] = []
    default_worker_name = next(iter(getattr(main_agent, "workers", {}) or {}), "")

    while True:
        main_prompt = _build_main_prompt(
            analysis_context,
            worker_results,
            stage="explore",
        )
        main_response = await _run_main_agent(main_agent, main_prompt)
        main_payload = _normalize_main_payload(
            main_response,
            stage="explore",
            default_worker_name=default_worker_name,
        )

        if main_payload["decision"] == "save":
            main_payload["worker_results"] = list(worker_results)
            return main_payload

        agent_name = main_payload["worker_agent_names"][0]
        task_description = main_payload["worker_task_descriptions"][0]
        await wait_if_run_paused()
        raw_result = await explorer_worker.run_named_task(
            task_description,
            agent_name=agent_name,
            context=analysis_context,
        )
        worker_results.append(
            {
                "agent_name": agent_name,
                "task_description": task_description,
                "result": parse_json_response(raw_result) or raw_result,
            }
        )


async def run_path_planning(
    path_planner: Any,
    analysis_context: str,
    planning_context: str = "",
) -> Dict[str, Any]:
    """执行单轮路径规划，并只返回 topology/node 两类可落盘内容。"""
    prompt = _join_prompt_sections(
        "[当前全局渗透上下文]",
        analysis_context,
        planning_context,
    )
    response = parse_json_response(await path_planner.run(prompt))
    result = normalize_save_payload(response)
    raw_plan = response.get("plan")
    if not isinstance(raw_plan, dict) and isinstance(response.get("tasks"), list):
        raw_plan = {
            "plan_id": response.get("plan_id") or "planner-output",
            "goal": response.get("goal") or "obtain flag",
            "tasks": response.get("tasks"),
            "max_concurrency": response.get("max_concurrency"),
            "metadata": response.get("metadata"),
        }
    plan_payload = Plan.from_dict(raw_plan or {}, default_goal="obtain flag").to_dict() if raw_plan else {}
    return {
        "save_to_topology": result.get("topology_updates", []),
        "save_to_nodes": result.get("node_updates", []),
        "plan": plan_payload,
        "planner_response": response,
    }


async def run_exploitation_group(
    main_agent: Any,
    exploiter_worker: Any,
    analysis_context: str,
) -> Dict[str, Any]:
    """执行漏洞利用循环：主 agent 要么继续派子任务，要么直接保存结束。"""
    worker_results: List[Dict[str, Any]] = []
    default_worker_name = next(iter(getattr(main_agent, "workers", {}) or {}), "")

    while True:
        main_prompt = _build_main_prompt(
            analysis_context,
            worker_results,
            stage="exploit",
        )
        main_response = await _run_main_agent(main_agent, main_prompt)
        main_payload = _normalize_main_payload(
            main_response,
            stage="exploit",
            default_worker_name=default_worker_name,
        )

        if main_payload["decision"] == "save":
            main_payload["worker_results"] = list(worker_results)
            return main_payload

        agent_name = main_payload["worker_agent_names"][0]
        task_description = main_payload["worker_task_descriptions"][0]
        await wait_if_run_paused()
        raw_result = await exploiter_worker.run_named_task(
            task_description,
            agent_name=agent_name,
            context=analysis_context,
        )
        worker_results.append(
            {
                "agent_name": agent_name,
                "task_description": task_description,
                "result": parse_json_response(raw_result) or raw_result,
            }
        )


async def run_context_summarization(
    summarizer: Any,
    analysis_context: str,
) -> Dict[str, Any]:
    """调用上下文精简 agent，并把返回内容整理成可直接覆盖写回的标准结构。"""
    prompt = _join_prompt_sections(
        "[当前全局渗透上下文]",
        analysis_context,
    )
    response = parse_json_response(await summarizer.run(prompt))
    raw_node_contents = response.get("node_contents") or []
    if isinstance(raw_node_contents, dict):
        raw_node_contents = [raw_node_contents]
    node_contents: List[Dict[str, str]] = []
    if isinstance(raw_node_contents, list):
        for item in raw_node_contents:
            if not isinstance(item, dict):
                continue
            node_id = str(item.get("node_id", "")).strip()
            content = str(item.get("content", "")).strip()
            if node_id and content:
                node_contents.append({"node_id": node_id, "content": content})
    return {
        "topology_content": str(response.get("topology_content", "")).strip(),
        "node_contents": node_contents,
    }

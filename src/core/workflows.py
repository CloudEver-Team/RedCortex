"""各阶段 agent 的调度胶水层：负责拼 prompt、解析 JSON、归一化落盘字段和多轮派发。"""

from __future__ import annotations

import json
from typing import Any, Dict, List

from src.core.run_events import wait_if_run_paused


def parse_json_response(response_text: str) -> Dict[str, Any]:
    """尽量从 agent 文本输出里解析 JSON 对象；解析失败返回空 dict 交给上层兜底。"""
    text = response_text.strip()
    if not text:
        return {}

    try:
        data = json.loads(text)
        return data if isinstance(data, dict) else {"data": data}
    except json.JSONDecodeError:
        pass

    # 兼容“前后夹了解释文字，中间才是 JSON”的模型输出：截首尾大括号再试一次。
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        try:
            data = json.loads(text[start : end + 1])
            return data if isinstance(data, dict) else {"data": data}
        except json.JSONDecodeError:
            return {}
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
            # seen 只做去重，不排序，保留主 agent 原始派发顺序。
            seen.add(text)
            result.append(text)
    return result


def _stringify_content(value: Any) -> str:
    """把 worker 历史结果转成 prompt 友好的文本，优先保留 JSON 缩进结构。"""
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False, indent=2, default=str)
    except TypeError:
        return str(value)


def normalize_save_payload(response: Dict[str, Any]) -> Dict[str, Any]:
    """兼容多种历史字段名，把 topology/node 写回内容统一整理成标准结构。"""
    topology_updates = _to_string_list(
        response.get("save_to_topology")
        or response.get("topology_updates")
        or response.get("topology_save_contents")
    )

    raw_node_updates = response.get("save_to_nodes") or response.get("node_updates") or []
    if isinstance(raw_node_updates, dict):
        # 允许模型误把单个 node 更新写成对象而不是数组，这里自动包一层列表。
        raw_node_updates = [raw_node_updates]
    node_updates: List[Dict[str, str]] = []
    if isinstance(raw_node_updates, list):
        for item in raw_node_updates:
            if not isinstance(item, dict):
                continue
            node_id = str(item.get("node_id", "")).strip()
            content = str(item.get("content", "")).strip()
            if node_id and content:
                node_updates.append({"node_id": node_id, "content": content})

    return {
        # 主 agent 没明确给 decision 时，根据是否有可保存内容做一次保守推断。
        "decision": str(response.get("decision", "")).strip() or ("save" if topology_updates or node_updates else ""),
        "has_valuable_information": bool(
            response.get("has_valuable_information", bool(topology_updates or node_updates))
        ),
        "summary": str(response.get("summary", "")).strip(),
        "topology_updates": topology_updates,
        "node_updates": node_updates,
    }


async def run_information_gathering_group(
    explorer: Any,
    explorer_worker: Any,
    topology_text: str,
    *,
    max_rounds: int = 3,
) -> Dict[str, Any]:
    """执行信息收集主/子 agent 多轮协作，直到主 agent 返回可保存结果或达到轮次上限。"""
    worker_results: List[Dict[str, Any]] = []

    for _ in range(max_rounds):
        await wait_if_run_paused()
        # 主 agent 每轮都同时看到最新 topology 快照和历史 worker 结果，用于决定继续派发还是保存。
        prompt = "\n\n".join(
            [
                "[当前全局渗透网络拓扑图文件内容]",
                topology_text.strip(),
                "[信息收集子agent结果]",
                _stringify_content(worker_results),
            ]
        )
        main_response = parse_json_response(await explorer.run(prompt))
        save_payload = normalize_save_payload(main_response)
        worker_agent_names = _to_string_list(
            main_response.get("worker_agent_names") or main_response.get("subagent_names")
        )[:1]
        # 当前主/子协作约束为“每轮只派 1 个子agent + 1 条任务”，多余返回项直接截断。
        worker_task_descriptions = _to_string_list(
            main_response.get("worker_task_descriptions") or main_response.get("task_descriptions")
        )[:1]
        has_save_content = bool(
            save_payload.get("topology_updates", []) or save_payload.get("node_updates", [])
        )
        decision = str(main_response.get("decision", "")).strip() or (
            "save" if has_save_content else ("collect" if worker_task_descriptions else "")
        )
        # worker 名称缺失时用 worker-N 占位，保证名称数组和任务数组可以 zip 对齐。
        planned_agent_names = [
            worker_agent_names[index] if index < len(worker_agent_names) and worker_agent_names[index] else f"worker-{index + 1}"
            for index, _ in enumerate(worker_task_descriptions)
        ]
        result = {
            "decision": decision,
            "save_to_topology": save_payload.get("topology_updates", []),
            "save_to_nodes": save_payload.get("node_updates", []),
            "worker_agent_names": planned_agent_names,
            "worker_task_descriptions": worker_task_descriptions,
        }

        if has_save_content or not worker_task_descriptions:
            # 已经有落盘内容，或者主 agent 不再派任务时，结束信息收集阶段。
            return result

        for agent_name, task_description in zip(planned_agent_names, worker_task_descriptions):
            await wait_if_run_paused()
            # worker 结果结构化后累计起来，下一轮再回灌给主 agent 做归纳和决策。
            raw_result = await explorer_worker.run_named_task(task_description, agent_name=agent_name)
            result_payload = parse_json_response(raw_result) or raw_result
            worker_results.append(
                {
                    "agent_name": agent_name,
                    "task_description": task_description,
                    "result": result_payload,
                }
            )

    raise RuntimeError(f"信息收集阶段达到最大轮次 {max_rounds}，但主agent仍未返回可保存结果")


async def run_path_planning(
    path_planner: Any,
    topology_text: str,
) -> Dict[str, Any]:
    """执行单轮路径规划，并只返回 topology/node 两类可落盘内容。"""
    prompt = "\n\n".join(
        [
            "[当前全局渗透网络拓扑图文件内容]",
            topology_text.strip(),
        ]
    )
    response = parse_json_response(await path_planner.run(prompt))
    result = normalize_save_payload(response)
    return {
        "save_to_topology": result.get("topology_updates", []),
        "save_to_nodes": result.get("node_updates", []),
    }


async def run_exploitation_group(
    exploiter: Any,
    exploiter_worker: Any,
    topology_text: str,
    *,
    max_rounds: int = 3,
) -> Dict[str, Any]:
    """执行漏洞利用主/子 agent 多轮协作，直到主 agent 决定保存或返回 flag。"""
    worker_results: List[Dict[str, Any]] = []

    for _ in range(max_rounds):
        await wait_if_run_paused()
        # 和信息收集阶段类似，主 agent 每轮读取 topology + 历史 worker 结果再拆下一轮任务。
        prompt = "\n\n".join(
            [
                "[当前全局渗透网络拓扑图文件内容]",
                topology_text.strip(),
                "[漏洞利用子agent结果]",
                _stringify_content(worker_results),
            ]
        )
        main_response = parse_json_response(await exploiter.run(prompt))
        save_payload = normalize_save_payload(main_response)
        worker_agent_names = _to_string_list(main_response.get("worker_agent_names") or main_response.get("subagent_names"))[:1]
        # 当前主/子协作约束为“每轮只派 1 个子agent + 1 条任务”，多余返回项直接截断。
        worker_task_descriptions = _to_string_list(
            main_response.get("worker_task_descriptions") or main_response.get("task_descriptions")
        )[:1]
        has_save_content = bool(
            save_payload.get("topology_updates", []) or save_payload.get("node_updates", [])
        )
        decision = str(main_response.get("decision", "")).strip() or (
            "save" if has_save_content else ("plan" if worker_task_descriptions else "")
        )
        planned_agent_names = [
            worker_agent_names[index] if index < len(worker_agent_names) and worker_agent_names[index] else f"worker-{index + 1}"
            for index, _ in enumerate(worker_task_descriptions)
        ]
        flag = main_response.get("flag", "")
        if not isinstance(flag, str):
            flag = ""
        flag = flag.strip()
        # flag 只信主 agent 明确返回的字符串；非字符串一律视为未拿到。
        result = {
            "decision": decision,
            "save_to_topology": save_payload.get("topology_updates", []),
            "save_to_nodes": save_payload.get("node_updates", []),
            "worker_agent_names": planned_agent_names,
            "worker_task_descriptions": worker_task_descriptions,
            "flag": flag,
        }

        if result["decision"] == "save" or not worker_task_descriptions:
            # 利用阶段可能“保存但未拿到 flag”，这时交给上层再进入下一整轮工作流。
            return result

        round_results: List[Dict[str, Any]] = []
        for agent_name, task_description in zip(
            result["worker_agent_names"],
            result["worker_task_descriptions"],
        ):
            await wait_if_run_paused()
            # 本轮每个 worker 的原始任务和结构化结果都保留下来，方便下一轮主 agent 复盘。
            raw_result = await exploiter_worker.run_named_task(task_description, agent_name=agent_name)
            result_payload = parse_json_response(raw_result) or raw_result
            round_results.append(
                {
                    "agent_name": agent_name,
                    "task_description": task_description,
                    "result": result_payload,
                }
            )
        worker_results.extend(round_results)

    raise RuntimeError(f"漏洞利用阶段达到最大轮次 {max_rounds}，但主agent仍未返回可保存结果")


async def run_context_summarization(
    summarizer: Any,
) -> Dict[str, Any]:
    """调用上下文精简 agent，并把返回内容整理成可直接覆盖写回的标准结构。"""
    prompt = ""
    response = parse_json_response(await summarizer.run(prompt))
    raw_node_contents = response.get("node_contents") or []
    if isinstance(raw_node_contents, dict):
        # 同样兼容模型把单节点结果误写成 dict 的情况。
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

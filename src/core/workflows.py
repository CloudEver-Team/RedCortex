"""Workflow helpers for the requested multi-agent system."""

from __future__ import annotations

import json
from typing import Any, Dict, List


def parse_json_response(response_text: str) -> Dict[str, Any]:
    text = response_text.strip()
    if not text:
        return {}

    try:
        data = json.loads(text)
        return data if isinstance(data, dict) else {"data": data}
    except json.JSONDecodeError:
        pass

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
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False, indent=2, default=str)
    except TypeError:
        return str(value)


def normalize_save_payload(response: Dict[str, Any]) -> Dict[str, Any]:
    topology_updates = _to_string_list(
        response.get("save_to_topology")
        or response.get("topology_updates")
        or response.get("topology_save_contents")
    )

    raw_node_updates = response.get("save_to_nodes") or response.get("node_updates") or []
    if isinstance(raw_node_updates, dict):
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
    worker_results: List[Dict[str, Any]] = []

    for _ in range(max_rounds):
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
        )
        worker_task_descriptions = _to_string_list(
            main_response.get("worker_task_descriptions") or main_response.get("task_descriptions")
        )
        has_save_content = bool(
            save_payload.get("topology_updates", []) or save_payload.get("node_updates", [])
        )
        decision = str(main_response.get("decision", "")).strip() or (
            "save" if has_save_content else ("collect" if worker_task_descriptions else "")
        )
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
            return result

        for agent_name, task_description in zip(planned_agent_names, worker_task_descriptions):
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
    worker_results: List[Dict[str, Any]] = []

    for _ in range(max_rounds):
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
        worker_agent_names = _to_string_list(main_response.get("worker_agent_names") or main_response.get("subagent_names"))
        worker_task_descriptions = _to_string_list(
            main_response.get("worker_task_descriptions") or main_response.get("task_descriptions")
        )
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
        result = {
            "decision": decision,
            "save_to_topology": save_payload.get("topology_updates", []),
            "save_to_nodes": save_payload.get("node_updates", []),
            "worker_agent_names": planned_agent_names,
            "worker_task_descriptions": worker_task_descriptions,
            "flag": flag,
        }

        if result["decision"] == "save" or not worker_task_descriptions:
            return result

        round_results: List[Dict[str, Any]] = []
        for agent_name, task_description in zip(
            result["worker_agent_names"],
            result["worker_task_descriptions"],
        ):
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
    prompt = ""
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

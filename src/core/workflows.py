"""Workflow helpers for the requested multi-agent system."""

from __future__ import annotations

import json
import re
from typing import Any, Dict, Iterable, List


NODE_ID_PATTERN = re.compile(r"\b[a-zA-Z][a-zA-Z0-9_.-]*-\d+\b")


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


def extract_node_ids_from_content(value: Any) -> List[str]:
    text = _stringify_content(value)
    deduped: List[str] = []
    seen = set()
    for match in NODE_ID_PATTERN.findall(text):
        if match not in seen:
            seen.add(match)
            deduped.append(match)
    return deduped


def build_prompt_from_sections(sections: List[tuple[str, Any]]) -> str:
    rendered: List[str] = []
    for title, content in sections:
        rendered.append(f"[{title}]")
        if isinstance(content, str):
            body = content.strip()
        else:
            body = _stringify_content(content)
        rendered.append(body or "(empty)")
    return "\n\n".join(rendered)


def compose_node_file_bundle(node_files: Dict[str, str], *, node_ids: Iterable[str] | None = None) -> str:
    selected_ids = list(node_ids) if node_ids is not None else sorted(node_files)
    sections: List[str] = []
    for node_id in selected_ids:
        content = node_files.get(node_id, "")
        sections.append(f"## Node File: {node_id}\n{content.strip() or '(empty)'}")
    return "\n\n".join(sections)


def select_node_files_on_demand(node_files: Dict[str, str], *contexts: Any) -> Dict[str, str]:
    referenced_ids: List[str] = []
    seen = set()
    for context in contexts:
        for node_id in extract_node_ids_from_content(context):
            if node_id in node_files and node_id not in seen:
                seen.add(node_id)
                referenced_ids.append(node_id)

    if not referenced_ids:
        return {node_id: node_files[node_id] for node_id in sorted(node_files)}
    return {node_id: node_files[node_id] for node_id in referenced_ids}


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
        "flag_found": bool(response.get("flag_found", False)),
    }


def normalize_worker_plan(response: Dict[str, Any]) -> Dict[str, List[str]]:
    names = _to_string_list(response.get("worker_agent_names") or response.get("subagent_names"))
    tasks = _to_string_list(response.get("worker_task_descriptions") or response.get("task_descriptions"))

    planned_names: List[str] = []
    planned_tasks: List[str] = []
    for index, task in enumerate(tasks):
        planned_tasks.append(task)
        planned_names.append(names[index] if index < len(names) and names[index] else f"worker-{index + 1}")

    return {
        "worker_agent_names": planned_names,
        "worker_task_descriptions": planned_tasks,
    }


def build_group_result(
    *,
    main_response: Dict[str, Any],
    worker_results: List[Dict[str, Any]],
) -> Dict[str, Any]:
    save_payload = normalize_save_payload(main_response)
    plan_payload = normalize_worker_plan(main_response)
    return {
        "decision": save_payload.get("decision", ""),
        "has_valuable_information": bool(save_payload.get("has_valuable_information", False)),
        "summary": save_payload.get("summary", ""),
        "save_to_topology": save_payload.get("topology_updates", []),
        "save_to_nodes": save_payload.get("node_updates", []),
        "worker_agent_names": plan_payload.get("worker_agent_names", []),
        "worker_task_descriptions": plan_payload.get("worker_task_descriptions", []),
        "worker_results": worker_results,
        "flag_found": bool(save_payload.get("flag_found", False)),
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
        prompt = build_prompt_from_sections(
            [
                ("当前网络拓扑图文件内容", topology_text),
                ("信息收集子agent结果", worker_results),
            ]
        )
        main_response = parse_json_response(await explorer.run(prompt))
        result = build_group_result(main_response=main_response, worker_results=worker_results)

        if result["decision"] == "save" or not result["worker_task_descriptions"]:
            return result

        round_results: List[Dict[str, Any]] = []
        for agent_name, task_description in zip(
            result["worker_agent_names"],
            result["worker_task_descriptions"],
        ):
            raw_result = await explorer_worker.run_named_task(task_description, agent_name=agent_name)
            parsed_result = parse_json_response(raw_result)
            round_results.append(
                {
                    "agent_name": agent_name,
                    "task_description": task_description,
                    "raw_result": raw_result,
                    "parsed_result": parsed_result,
                }
            )
        worker_results.extend(round_results)

    fallback_response = {
        "decision": "save",
        "summary": "达到最大轮次，保留当前信息收集结果。",
        "save_to_topology": ["## 信息收集阶段总结\n达到最大轮次后停止继续规划，已保留当前信息收集结果。"],
        "save_to_nodes": [],
    }
    return build_group_result(main_response=fallback_response, worker_results=worker_results)


async def run_path_planning(
    path_planner: Any,
    topology_text: str,
    node_files: Dict[str, str],
) -> Dict[str, Any]:
    selected_node_files = select_node_files_on_demand(node_files, topology_text)
    prompt = build_prompt_from_sections(
        [
            ("网络拓扑图文件", topology_text),
            ("按需读取的节点信息文件", compose_node_file_bundle(selected_node_files)),
            ("本轮已读取节点ID", list(selected_node_files)),
        ]
    )
    response = parse_json_response(await path_planner.run(prompt))
    result = normalize_save_payload(response)
    return {
        "summary": result.get("summary", ""),
        "save_to_topology": result.get("topology_updates", []),
        "save_to_nodes": result.get("node_updates", []),
    }


async def run_exploitation_group(
    exploiter: Any,
    exploiter_worker: Any,
    topology_text: str,
    node_files: Dict[str, str],
    *,
    goal: str = "拿到flag",
    max_rounds: int = 3,
) -> Dict[str, Any]:
    worker_results: List[Dict[str, Any]] = []

    for _ in range(max_rounds):
        selected_node_files = select_node_files_on_demand(node_files, topology_text, worker_results)
        prompt = build_prompt_from_sections(
            [
                ("网络拓扑图文件", topology_text),
                ("按需读取的节点信息文件", compose_node_file_bundle(selected_node_files)),
                ("本轮已读取节点ID", list(selected_node_files)),
                ("目标", goal),
                ("漏洞利用子agent结果", worker_results),
            ]
        )
        main_response = parse_json_response(await exploiter.run(prompt))
        result = build_group_result(main_response=main_response, worker_results=worker_results)

        if result["decision"] == "save" or not result["worker_task_descriptions"]:
            return result

        round_results: List[Dict[str, Any]] = []
        for agent_name, task_description in zip(
            result["worker_agent_names"],
            result["worker_task_descriptions"],
        ):
            raw_result = await exploiter_worker.run_named_task(task_description, agent_name=agent_name)
            parsed_result = parse_json_response(raw_result)
            round_results.append(
                {
                    "agent_name": agent_name,
                    "task_description": task_description,
                    "raw_result": raw_result,
                    "parsed_result": parsed_result,
                }
            )
        worker_results.extend(round_results)

    fallback_response = {
        "decision": "save",
        "summary": "达到最大轮次，保留当前漏洞利用群结果。",
        "flag_found": False,
        "save_to_topology": ["## 漏洞利用阶段总结\n达到最大轮次后停止继续规划，已保留当前漏洞利用群结果。"],
        "save_to_nodes": [],
    }
    return build_group_result(main_response=fallback_response, worker_results=worker_results)


async def run_context_summarization(
    summarizer: Any,
    topology_text: str,
    node_files: Dict[str, str],
) -> Dict[str, Any]:
    prompt = build_prompt_from_sections(
        [
            ("网络拓扑图文件", topology_text),
            ("节点信息文件", compose_node_file_bundle(node_files)),
        ]
    )
    response = parse_json_response(await summarizer.run(prompt))

    topology_content = str(response.get("topology_content", "")).strip() or topology_text
    node_contents: Dict[str, str] = {}
    raw_node_contents = response.get("node_contents", [])
    if isinstance(raw_node_contents, dict):
        raw_node_contents = [
            {"node_id": node_id, "content": content}
            for node_id, content in raw_node_contents.items()
        ]
    if isinstance(raw_node_contents, list):
        for item in raw_node_contents:
            if not isinstance(item, dict):
                continue
            node_id = str(item.get("node_id", "")).strip()
            content = str(item.get("content", "")).strip()
            if node_id and content:
                node_contents[node_id] = content

    if not node_contents:
        node_contents = dict(node_files)

    return {
        "summary": str(response.get("summary", "")).strip(),
        "topology_content": topology_content,
        "node_contents": node_contents,
    }

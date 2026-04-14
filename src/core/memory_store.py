"""Simplified memory store: topology files are the primary knowledge carrier.

This module only manages operational JSONL records (flags, actions, decisions)
and plan/task-graph JSON. All knowledge context comes from topology.md + node files.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any


def _ensure_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    return path


class MemoryStore:
    def __init__(self, state_dir: str | Path, *, topology_file: str | Path | None = None) -> None:
        self.state_dir = _ensure_dir(Path(state_dir))
        self.plan_path = self.state_dir / "plan.json"
        self.task_graph_path = self.state_dir / "task_graph.json"
        self.decisions_path = self.state_dir / "decisions.jsonl"
        self.actions_path = self.state_dir / "actions.jsonl"
        self.flags_path = self.state_dir / "flags.jsonl"
        self.topology_file: Path | None = Path(topology_file) if topology_file else None

    # ── generic helpers ──────────────────────────────────────────

    def _load_json(self, path: Path, default: Any) -> Any:
        if not path.exists():
            return default
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return default
        return payload

    def _save_json(self, path: Path, payload: Any) -> None:
        path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n",
            encoding="utf-8",
        )

    def _append_jsonl_record(self, path: Path, payload: dict[str, Any], *, prefix: str) -> dict[str, Any]:
        record = dict(payload)
        record.setdefault("id", f"{prefix}-{datetime.now().strftime('%Y%m%d%H%M%S%f')}")
        record.setdefault("created_at", datetime.now().isoformat())
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
        return record

    def _load_jsonl_records(self, path: Path) -> list[dict[str, Any]]:
        if not path.exists():
            return []
        result: list[dict[str, Any]] = []
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(payload, dict):
                result.append(payload)
        return result

    # ── plan & task graph ────────────────────────────────────────

    def save_plan(self, payload: dict[str, Any]) -> None:
        self._save_json(self.plan_path, payload)

    def load_plan(self) -> dict[str, Any]:
        payload = self._load_json(self.plan_path, {})
        return payload if isinstance(payload, dict) else {}

    def save_task_graph(self, payload: dict[str, Any]) -> None:
        self._save_json(self.task_graph_path, payload)

    def load_task_graph(self) -> dict[str, Any]:
        payload = self._load_json(self.task_graph_path, {})
        return payload if isinstance(payload, dict) else {}

    # ── flags ────────────────────────────────────────────────────

    def append_flag(self, value: str, *, source: str = "") -> None:
        value = str(value).strip()
        if not value:
            return
        existing = set(self.load_flags())
        if value in existing:
            return
        self._append_jsonl_record(self.flags_path, {
            "value": value,
            "source": source,
        }, prefix="flag")

    def load_flags(self) -> list[str]:
        seen: set[str] = set()
        values: list[str] = []
        for rec in self._load_jsonl_records(self.flags_path):
            v = str(rec.get("value") or "").strip()
            if v and v not in seen:
                seen.add(v)
                values.append(v)
        return values

    # ── decisions ────────────────────────────────────────────────

    def append_decision(self, payload: dict[str, Any]) -> None:
        record = dict(payload)
        record.setdefault("created_at", datetime.now().isoformat())
        with self.decisions_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")

    def load_decisions(self) -> list[dict[str, Any]]:
        return self._load_jsonl_records(self.decisions_path)

    # ── actions (includes stalls & rejected as status variants) ──

    def append_action(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._append_jsonl_record(self.actions_path, payload, prefix="action")

    def load_actions(self, *, limit: int | None = None) -> list[dict[str, Any]]:
        records = self._load_jsonl_records(self.actions_path)
        if limit is not None:
            return records[-max(0, int(limit)):]
        return records

    # stall / rejected are now action records with special status
    def append_stall(self, payload: dict[str, Any]) -> dict[str, Any]:
        record = dict(payload)
        record["status"] = "stall"
        return self.append_action(record)

    def load_stalls(self, *, limit: int | None = None) -> list[dict[str, Any]]:
        records = [r for r in self._load_jsonl_records(self.actions_path) if r.get("status") == "stall"]
        if limit is not None:
            return records[-max(0, int(limit)):]
        return records

    def append_rejected(self, payload: dict[str, Any]) -> dict[str, Any]:
        record = dict(payload)
        record["status"] = "rejected"
        return self.append_action(record)

    def load_rejected(self, *, limit: int | None = None) -> list[dict[str, Any]]:
        records = [r for r in self._load_jsonl_records(self.actions_path) if r.get("status") == "rejected"]
        if limit is not None:
            return records[-max(0, int(limit)):]
        return records

    # ── topology-based prompt context ────────────────────────────

    def _read_topology_tail(self, max_chars: int = 6000) -> str:
        if not self.topology_file or not self.topology_file.exists():
            return ""
        text = self.topology_file.read_text(encoding="utf-8", errors="replace")
        if len(text) <= max_chars:
            return text
        return "... (truncated) ...\n" + text[-max_chars:]

    def _list_node_summaries(self, max_nodes: int = 10) -> list[str]:
        if not self.topology_file:
            return []
        nodes_dir = self.topology_file.parent / "nodes"
        if not nodes_dir.is_dir():
            return []
        summaries: list[str] = []
        for md in sorted(nodes_dir.glob("*.md"))[:max_nodes]:
            first_lines = md.read_text(encoding="utf-8", errors="replace").strip().splitlines()[:3]
            summaries.append(f"[{md.stem}] {' | '.join(first_lines)}")
        return summaries

    def build_prompt_context(self, *, max_facts: int = 12, max_scenes: int = 4, arena_id: str = "") -> str:
        lines: list[str] = []
        # topology snapshot
        topo = self._read_topology_tail(max_chars=6000)
        if topo:
            lines.append("[Network Topology]")
            lines.append(topo)
        # node summaries
        nodes = self._list_node_summaries(max_nodes=8)
        if nodes:
            lines.append("[Node Summaries]")
            lines.extend(nodes)
        # flags
        flags = self.load_flags()
        if flags:
            lines.append("[Verified Flags]")
            for flag in flags:
                lines.append(f"- {flag}")
        # recent decisions
        decisions = self.load_decisions()
        if decisions:
            lines.append("[Recent Decisions]")
            for item in decisions[-3:]:
                lines.append(
                    f"- {item.get('stage', 'stage')}: {item.get('summary', '')} "
                    f"(status={item.get('status', '')})"
                )
        # recent actions (including stalls and rejected)
        actions = self.load_actions(limit=6)
        if actions:
            lines.append("[Recent Actions]")
            for item in actions:
                lines.append(
                    f"- {item.get('task_id', 'task')} owner={item.get('owner', '')} "
                    f"strategy={item.get('strategy', '')} status={item.get('status', '')} "
                    f"summary={item.get('summary', '')}"
                )
        return "\n".join(lines).strip()

    def build_round_failure_summary(self, *, max_items: int = 10) -> str:
        actions = self.load_actions()
        failed_actions = [a for a in actions if a.get("failure_level", "ok") != "ok"]
        stalls = [a for a in actions if a.get("status") == "stall"]
        rejected = [a for a in actions if a.get("status") == "rejected"]

        if not failed_actions and not stalls and not rejected:
            return ""

        lines: list[str] = ["[上轮失败分析 — 请据此调整本轮策略]"]

        level_labels = {
            "L0_empty": "L0 空结果（Agent 未产出任何发现）",
            "L1_tool_error": "L1 工具/执行错误（超时、崩溃、连接失败）",
            "L2_prerequisite": "L2 前置条件未满足（权限不足、认证缺失、WAF 拦截）",
            "L3_wrong_hypothesis": "L3 假设错误（发现被裁决为可疑/无效）",
        }
        by_level: dict[str, list[dict]] = {}
        for action in failed_actions:
            level = str(action.get("failure_level") or "L0_empty")
            by_level.setdefault(level, []).append(action)

        items_emitted = 0
        for level_key in ("L1_tool_error", "L2_prerequisite", "L3_wrong_hypothesis", "L0_empty"):
            group = by_level.get(level_key, [])
            if not group:
                continue
            label = level_labels.get(level_key, level_key)
            lines.append(f"  [{label}]")
            for action in group[-3:]:
                if items_emitted >= max_items:
                    break
                task_id = action.get("task_id", "?")
                owner = action.get("owner", "?")
                strategy = action.get("strategy", "")
                summary = str(action.get("result_summary") or action.get("summary") or "").strip()[:120]
                lines.append(f"  - task={task_id} agent={owner} strategy={strategy}: {summary}")
                items_emitted += 1

        if stalls:
            lines.append("  [停滞检测]")
            for item in stalls[-3:]:
                msg = str(item.get("message") or "").strip()[:140]
                lines.append(f"  - {item.get('task_id', item.get('scope', '?'))}: {msg}")

        if rejected:
            lines.append("  [已拒绝策略 — 本轮不应重复]")
            for item in rejected[-4:]:
                strategy = item.get("strategy", item.get("task_id", "?"))
                reason = str(item.get("reason") or "").strip()[:100]
                lines.append(f"  - {strategy} (owner={item.get('owner', '?')}): {reason}")

        lines.append("  [建议]")
        if by_level.get("L1_tool_error"):
            lines.append("  - L1 错误: 考虑换用备选工具或调整超时参数")
        if by_level.get("L2_prerequisite"):
            lines.append("  - L2 前置: 需要先获取凭据或绕过 WAF，然后再尝试当前攻击面")
        if by_level.get("L3_wrong_hypothesis"):
            lines.append("  - L3 假设: 当前攻击假设无效，应切换到完全不同的攻击面")
        if by_level.get("L0_empty"):
            lines.append("  - L0 空结果: 目标可能需要更深入的侦察或不同的扫描方式")

        return "\n".join(lines).strip()

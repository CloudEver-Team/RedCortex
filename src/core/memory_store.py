"""Typed memory store persisted in the task workspace state directory."""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from src.core.arena_profiles import get_arena_memory_limits

URL_PATTERN = re.compile(r"https?://[^\s)\]>\"']+")
PORT_PATTERN = re.compile(r"\b(?:(?:[1-9]\d{0,4}))\b")
COOKIE_PATTERN = re.compile(r"(?i)\b(cookie|session|csrf|token|bearer)\b")


def _ensure_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    return path


class MemoryStore:
    def __init__(self, state_dir: str | Path) -> None:
        self.state_dir = _ensure_dir(Path(state_dir))
        self.facts_path = self.state_dir / "facts.jsonl"
        self.plan_path = self.state_dir / "plan.json"
        self.task_graph_path = self.state_dir / "task_graph.json"
        self.scenes_path = self.state_dir / "scenes.json"
        self.sessions_path = self.state_dir / "sessions.json"
        self.decisions_path = self.state_dir / "decisions.jsonl"
        self.actions_path = self.state_dir / "actions.jsonl"
        self.stalls_path = self.state_dir / "stalls.jsonl"
        self.rejected_path = self.state_dir / "rejected.jsonl"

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

    def append_fact(self, fact: dict[str, Any]) -> None:
        """Upsert a fact: if a fact with the same ``key`` exists, update it in place; otherwise append."""
        fact = dict(fact)
        key = str(fact.get("key") or "").strip()
        fact.setdefault("id", f"fact-{datetime.now().strftime('%Y%m%d%H%M%S%f')}")
        fact.setdefault("created_at", datetime.now().isoformat())
        fact["updated_at"] = datetime.now().isoformat()

        if key:
            existing = self.load_facts()
            replaced = False
            updated: list[dict[str, Any]] = []
            for old in existing:
                old_key = str(old.get("key") or "").strip()
                if old_key == key:
                    merged = dict(old)
                    # Always update metadata fields
                    for meta_key in ("source_task", "evidence", "status", "type", "updated_at"):
                        if fact.get(meta_key):
                            merged[meta_key] = fact[meta_key]
                    # Only update value/confidence if new confidence >= old
                    try:
                        new_conf = float(fact.get("confidence") or 0)
                        old_conf = float(old.get("confidence") or 0)
                    except (TypeError, ValueError):
                        new_conf, old_conf = 0.0, 0.0
                    if new_conf >= old_conf:
                        merged["value"] = fact.get("value", old.get("value", ""))
                        merged["confidence"] = fact.get("confidence", old.get("confidence"))
                    updated.append(merged)
                    replaced = True
                else:
                    updated.append(old)
            if replaced:
                self._save_facts(updated)
                return
        # New key or empty key — append
        with self.facts_path.open("a", encoding="utf-8") as file_obj:
            file_obj.write(json.dumps(fact, ensure_ascii=False, default=str) + "\n")

    def _save_facts(self, facts: list[dict[str, Any]]) -> None:
        """Rewrite the entire facts file (used after upsert merges)."""
        with self.facts_path.open("w", encoding="utf-8") as file_obj:
            for fact in facts:
                file_obj.write(json.dumps(fact, ensure_ascii=False, default=str) + "\n")

    def _append_jsonl_record(self, path: Path, payload: dict[str, Any], *, prefix: str) -> dict[str, Any]:
        record = dict(payload)
        record.setdefault("id", f"{prefix}-{datetime.now().strftime('%Y%m%d%H%M%S%f')}")
        record.setdefault("created_at", datetime.now().isoformat())
        with path.open("a", encoding="utf-8") as file_obj:
            file_obj.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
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

    def append_facts(self, facts: list[dict[str, Any]]) -> None:
        for fact in facts:
            if isinstance(fact, dict):
                self.append_fact(fact)

    def load_facts(self) -> list[dict[str, Any]]:
        if not self.facts_path.exists():
            return []
        result: list[dict[str, Any]] = []
        for line in self.facts_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(payload, dict):
                result.append(payload)
        return result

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

    def save_scenes(self, scenes: list[dict[str, Any]]) -> None:
        self._save_json(self.scenes_path, scenes)

    def load_scenes(self) -> list[dict[str, Any]]:
        payload = self._load_json(self.scenes_path, [])
        return payload if isinstance(payload, list) else []

    def save_sessions(self, sessions: list[dict[str, Any]]) -> None:
        self._save_json(self.sessions_path, sessions)

    def load_sessions(self) -> list[dict[str, Any]]:
        payload = self._load_json(self.sessions_path, [])
        return payload if isinstance(payload, list) else []

    def upsert_session(self, session_payload: dict[str, Any]) -> None:
        session_name = str(session_payload.get("session_name") or "").strip()
        if not session_name:
            return
        sessions = [item for item in self.load_sessions() if str(item.get("session_name") or "").strip() != session_name]
        sessions.append({**session_payload, "updated_at": datetime.now().isoformat()})
        self.save_sessions(sessions)

    def append_decision(self, payload: dict[str, Any]) -> None:
        record = dict(payload)
        record.setdefault("created_at", datetime.now().isoformat())
        with self.decisions_path.open("a", encoding="utf-8") as file_obj:
            file_obj.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")

    def load_decisions(self) -> list[dict[str, Any]]:
        if not self.decisions_path.exists():
            return []
        result: list[dict[str, Any]] = []
        for line in self.decisions_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(payload, dict):
                result.append(payload)
        return result

    def append_action(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._append_jsonl_record(self.actions_path, payload, prefix="action")

    def load_actions(self, *, limit: int | None = None) -> list[dict[str, Any]]:
        records = self._load_jsonl_records(self.actions_path)
        if limit is not None:
            return records[-max(0, int(limit)) :]
        return records

    def append_stall(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._append_jsonl_record(self.stalls_path, payload, prefix="stall")

    def load_stalls(self, *, limit: int | None = None) -> list[dict[str, Any]]:
        records = self._load_jsonl_records(self.stalls_path)
        if limit is not None:
            return records[-max(0, int(limit)) :]
        return records

    def append_rejected(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._append_jsonl_record(self.rejected_path, payload, prefix="rejected")

    def load_rejected(self, *, limit: int | None = None) -> list[dict[str, Any]]:
        records = self._load_jsonl_records(self.rejected_path)
        if limit is not None:
            return records[-max(0, int(limit)) :]
        return records

    def load_flags(self) -> list[str]:
        values: list[str] = []
        seen: set[str] = set()
        for fact in self.load_facts():
            if str(fact.get("type") or "") != "flag":
                continue
            value = str(fact.get("value") or "").strip()
            if not value or value in seen:
                continue
            seen.add(value)
            values.append(value)
        return values

    def _compress_facts(self, facts: list[dict[str, Any]], *, limit: int) -> list[dict[str, Any]]:
        ranked: list[dict[str, Any]] = []
        seen_keys: set[str] = set()
        for fact in reversed(facts):
            if not isinstance(fact, dict):
                continue
            key = str(fact.get("key") or fact.get("id") or "").strip()
            if key in seen_keys:
                continue
            seen_keys.add(key)
            ranked.append(fact)
            if len(ranked) >= limit:
                break
        return list(reversed(ranked))

    def build_prompt_context(self, *, max_facts: int = 12, max_scenes: int = 4, arena_id: str = "") -> str:
        limits = get_arena_memory_limits(arena_id or "")
        max_facts = min(max_facts, limits["facts"])
        max_scenes = min(max_scenes, limits["scenes"])
        lines: list[str] = []
        scenes = self.load_scenes()
        if scenes:
            lines.append("[Structured Scenes]")
            for scene in scenes[: max(1, max_scenes)]:
                lines.append(f"- {scene.get('scene_id', '')}: {scene.get('title', '')}")
                apis = ", ".join(str(item) for item in (scene.get("apis") or [])[:5])
                if apis:
                    lines.append(f"  apis: {apis}")
                auth = ", ".join(str(item) for item in (scene.get("auth") or [])[:4])
                if auth:
                    lines.append(f"  auth: {auth}")
                vulns = ", ".join(str(item) for item in (scene.get("candidate_vulns") or [])[:4])
                if vulns:
                    lines.append(f"  candidate_vulns: {vulns}")
        facts = self._compress_facts(self.load_facts(), limit=max(1, max_facts))
        if facts:
            lines.append("[Typed Facts]")
            for fact in facts:
                lines.append(
                    f"- {fact.get('type', 'fact')}::{fact.get('key', '')} = {fact.get('value', '')} "
                    f"(confidence={fact.get('confidence', '')}, source={fact.get('source_task', '')})"
                )
        flags = self.load_flags()
        if flags:
            lines.append("[Verified Flags]")
            for flag in flags[: limits["facts"]]:
                lines.append(f"- {flag}")
        decisions = self.load_decisions()
        if decisions:
            lines.append("[Recent Decisions]")
            for item in decisions[-3:]:
                lines.append(
                    f"- {item.get('stage', 'stage')}: {item.get('summary', '')} "
                    f"(status={item.get('status', '')})"
                )
        rejected_items = self.load_rejected(limit=4)
        if rejected_items:
            lines.append("[Rejected Strategies]")
            for item in rejected_items:
                lines.append(
                    f"- {item.get('strategy', item.get('task_id', 'unknown'))}: {item.get('reason', '')} "
                    f"(owner={item.get('owner', '')}, stage={item.get('stage', '')})"
                )
        stalls = self.load_stalls(limit=3)
        if stalls:
            lines.append("[Recent Stalls]")
            for item in stalls:
                lines.append(
                    f"- {item.get('task_id', item.get('scope', 'unknown'))}: {item.get('message', '')} "
                    f"(result_count={item.get('count', '')})"
                )
        actions = self.load_actions(limit=4)
        if actions:
            lines.append("[Recent Action Attempts]")
            for item in actions:
                lines.append(
                    f"- {item.get('task_id', 'task')} owner={item.get('owner', '')} "
                    f"strategy={item.get('strategy', '')} status={item.get('status', '')} "
                    f"summary={item.get('summary', '')}"
                )
        sessions = self.load_sessions()
        if sessions:
            lines.append("[Active Sessions]")
            for session in sessions[-limits["sessions"]:]:
                lines.append(
                    f"- {session.get('session_name', '')}: branch={session.get('branch_id', '')}, "
                    f"session_key={session.get('session_key', '')}, status={session.get('status', '')}"
                )
        return "\n".join(lines).strip()

    def extract_facts_from_text(
        self,
        text: str,
        *,
        source_task: str,
        evidence_ids: list[str] | None = None,
        default_type: str = "asset",
    ) -> list[dict[str, Any]]:
        payload: list[dict[str, Any]] = []
        evidence_refs = list(evidence_ids or [])
        for url in URL_PATTERN.findall(text or "")[:10]:
            payload.append(
                {
                    "type": default_type,
                    "key": f"url::{url}",
                    "value": url,
                    "confidence": 0.6,
                    "source_task": source_task,
                    "evidence": evidence_refs,
                    "status": "observed",
                }
            )
        if COOKIE_PATTERN.search(text or ""):
            payload.append(
                {
                    "type": "credential",
                    "key": f"session-hint::{source_task}",
                    "value": "session_or_token_observed",
                    "confidence": 0.55,
                    "source_task": source_task,
                    "evidence": evidence_refs,
                    "status": "candidate",
                }
            )
        return payload

    def extract_facts_from_result(
        self,
        result: dict[str, Any],
        *,
        source_task: str,
        evidence_ids: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        facts: list[dict[str, Any]] = []
        evidence_refs = list(evidence_ids or [])
        for finding in result.get("findings", []) if isinstance(result.get("findings"), list) else []:
            text = str(finding or "").strip()
            if not text:
                continue
            facts.append(
                {
                    "type": "finding",
                    "key": f"finding::{source_task}::{len(facts) + 1}",
                    "value": text,
                    "confidence": 0.75,
                    "source_task": source_task,
                    "evidence": evidence_refs,
                    "status": "confirmed" if evidence_refs else "candidate",
                }
            )
            facts.extend(self.extract_facts_from_text(text, source_task=source_task, evidence_ids=evidence_refs))
        flag = str(result.get("flag", "")).strip()
        if flag:
            facts.append(
                {
                    "type": "flag",
                    "key": "flag",
                    "value": flag,
                    "confidence": 1.0,
                    "source_task": source_task,
                    "evidence": evidence_refs,
                    "status": "confirmed",
                }
            )
        for item in result.get("flags", []) if isinstance(result.get("flags"), list) else []:
            flag_item = str(item or "").strip()
            if not flag_item:
                continue
            facts.append(
                {
                    "type": "flag",
                    "key": f"flag::{flag_item}",
                    "value": flag_item,
                    "confidence": 1.0,
                    "source_task": source_task,
                    "evidence": evidence_refs,
                    "status": "confirmed",
                }
            )
        save_to_topology = result.get("save_to_topology", []) if isinstance(result.get("save_to_topology"), list) else []
        for item in save_to_topology:
            text = str(item or "").strip()
            if text:
                facts.extend(self.extract_facts_from_text(text, source_task=source_task, evidence_ids=evidence_refs))
        return facts

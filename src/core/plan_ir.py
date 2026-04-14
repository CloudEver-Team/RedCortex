"""Plan IR definitions and normalization helpers for executable task graphs."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any


def _slugify(value: Any, *, default: str = "task") -> str:
    text = re.sub(r"[^a-zA-Z0-9._-]+", "-", str(value or "").strip()).strip("-.").lower()
    return text or default


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]


def _as_str_list(value: Any) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for item in _as_list(value):
        text = str(item or "").strip()
        if text and text not in seen:
            seen.add(text)
            result.append(text)
    return result


@dataclass(slots=True)
class RetryPolicy:
    max_attempts: int = 1
    on: str = "manual"
    backoff_seconds: float = 0.0

    @classmethod
    def from_dict(cls, payload: Any) -> "RetryPolicy":
        if not isinstance(payload, dict):
            return cls()
        try:
            max_attempts = max(1, int(payload.get("max_attempts") or 1))
        except (TypeError, ValueError):
            max_attempts = 1
        try:
            backoff_seconds = max(0.0, float(payload.get("backoff_seconds") or 0.0))
        except (TypeError, ValueError):
            backoff_seconds = 0.0
        return cls(
            max_attempts=max_attempts,
            on=str(payload.get("on") or "manual").strip() or "manual",
            backoff_seconds=backoff_seconds,
        )


@dataclass(slots=True)
class StopCondition:
    type: str
    key: str = ""
    value: Any = None

    @classmethod
    def from_dict(cls, payload: Any) -> "StopCondition":
        if not isinstance(payload, dict):
            return cls(type=str(payload or "manual").strip() or "manual")
        return cls(
            type=str(payload.get("type") or "manual").strip() or "manual",
            key=str(payload.get("key") or "").strip(),
            value=payload.get("value"),
        )


@dataclass(slots=True)
class PlanTask:
    id: str
    stage: str
    owner: str
    description: str
    strategy: str = ""
    branch_id: str = ""
    depends_on: list[str] = field(default_factory=list)
    inputs: dict[str, Any] = field(default_factory=dict)
    session_key: str = ""
    expected_evidence: list[str] = field(default_factory=list)
    stop_conditions: list[StopCondition] = field(default_factory=list)
    retry_policy: RetryPolicy = field(default_factory=RetryPolicy)
    metadata: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(
        cls,
        payload: dict[str, Any],
        *,
        index: int = 0,
        default_stage: str = "exploit",
        default_owner: str = "web-vuln-agent",
    ) -> "PlanTask":
        raw_id = str(payload.get("id") or "").strip()
        description = str(
            payload.get("description")
            or payload.get("task_description")
            or payload.get("task")
            or payload.get("goal")
            or payload.get("strategy")
            or f"{default_stage}-{index + 1}"
        ).strip()
        owner = str(payload.get("owner") or payload.get("agent_name") or default_owner).strip() or default_owner
        stage = str(payload.get("stage") or "").strip().lower()
        if not stage:
            stage = infer_stage_from_task_text(description) if description else default_stage
        strategy = str(payload.get("strategy") or "").strip()
        branch_id = str(payload.get("branch_id") or payload.get("branch") or "").strip()
        session_key = str(payload.get("session_key") or "").strip()
        if not session_key:
            session_key = f"{strategy or stage}:{_slugify(description[:40], default='task')}"
        metadata = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
        stop_conditions_raw = _as_list(payload.get("stop_conditions"))
        stop_conditions = (
            [StopCondition.from_dict(item) for item in stop_conditions_raw]
            if stop_conditions_raw
            else [StopCondition(type="flag_found")]
        )
        retry_raw = payload.get("retry_policy")
        retry_policy = (
            RetryPolicy.from_dict(retry_raw)
            if isinstance(retry_raw, dict)
            else RetryPolicy(max_attempts=3, on="empty_or_duplicate")
        )
        return cls(
            id=_slugify(raw_id or description, default=f"{stage}-{index + 1}"),
            stage=stage,
            owner=owner,
            description=description,
            strategy=strategy,
            branch_id=branch_id or _slugify(strategy or stage, default=stage),
            depends_on=_as_str_list(payload.get("depends_on")),
            inputs=payload.get("inputs") if isinstance(payload.get("inputs"), dict) else {},
            session_key=session_key,
            expected_evidence=_as_str_list(payload.get("expected_evidence")),
            stop_conditions=stop_conditions,
            retry_policy=retry_policy,
            metadata=dict(metadata),
        )

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["stop_conditions"] = [asdict(item) for item in self.stop_conditions]
        payload["retry_policy"] = asdict(self.retry_policy)
        return payload


@dataclass(slots=True)
class Plan:
    plan_id: str
    goal: str
    tasks: list[PlanTask] = field(default_factory=list)
    max_concurrency: dict[str, int] = field(default_factory=lambda: {"global": 3, "recon": 2, "exploit": 1})
    metadata: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(
        cls,
        payload: dict[str, Any],
        *,
        default_goal: str = "obtain flag",
    ) -> "Plan":
        tasks_payload = payload.get("tasks")
        if not isinstance(tasks_payload, list):
            tasks_payload = []
        max_concurrency = payload.get("max_concurrency")
        if not isinstance(max_concurrency, dict):
            max_concurrency = {"global": 3, "recon": 2, "exploit": 1}
        tasks = [
            PlanTask.from_dict(item, index=index)
            for index, item in enumerate(tasks_payload)
            if isinstance(item, dict)
        ]
        metadata = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
        return cls(
            plan_id=_slugify(payload.get("plan_id") or "plan", default="plan"),
            goal=str(payload.get("goal") or default_goal).strip() or default_goal,
            tasks=tasks,
            max_concurrency={
                "global": max(1, int(max_concurrency.get("global") or 3)),
                "recon": max(1, int(max_concurrency.get("recon") or 2)),
                "exploit": max(1, int(max_concurrency.get("exploit") or 1)),
            },
            metadata=dict(metadata),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "plan_id": self.plan_id,
            "goal": self.goal,
            "tasks": [task.to_dict() for task in self.tasks],
            "max_concurrency": dict(self.max_concurrency),
            "metadata": dict(self.metadata),
        }


def infer_stage_from_task_text(text: str) -> str:
    lowered = str(text or "").lower()
    exploit_keywords = ("xss", "sqli", "ssti", "idor", "bypass", "upload", "lfi", "rce", "flag", "exploit")
    if any(keyword in lowered for keyword in exploit_keywords):
        return "exploit"
    return "recon"


def infer_owner_for_stage(stage: str) -> str:
    normalized = str(stage or "").strip().lower()
    if normalized == "recon":
        return "recon-agent"
    return "web-vuln-agent"


def build_fallback_plan(
    *,
    goal: str,
    task_descriptions: list[str],
    owner: str = "",
    stage: str = "",
    metadata: dict[str, Any] | None = None,
) -> Plan:
    normalized_stage = stage or "exploit"
    normalized_owner = owner or infer_owner_for_stage(normalized_stage)
    tasks = [
        PlanTask(
            id=_slugify(f"{normalized_stage}-{index + 1}-{task_description[:40]}", default=f"{normalized_stage}-{index + 1}"),
            stage=normalized_stage,
            owner=normalized_owner,
            description=task_description.strip(),
            branch_id=_slugify(normalized_stage, default=normalized_stage),
        )
        for index, task_description in enumerate(task_descriptions)
        if str(task_description or "").strip()
    ]
    return Plan(
        plan_id=_slugify(f"{normalized_stage}-fallback-plan", default="fallback-plan"),
        goal=goal.strip() or "obtain flag",
        tasks=tasks,
        metadata=dict(metadata or {}),
    )

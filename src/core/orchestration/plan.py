"""Plan IR definitions for the executable task graph used by the scheduler."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any, Iterable


VALID_PLAN_TASK_STAGES = {"recon", "exploit"}


def _slugify(value: Any, *, default: str = "task") -> str:
    text = re.sub(r"[^a-zA-Z0-9._-]+", "-", str(value or "").strip()).strip("-.").lower()
    return text or default


def _as_str_list(value: Any) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    items = value if isinstance(value, list) else ([] if value is None else [value])
    for item in items:
        text = str(item or "").strip()
        if text and text not in seen:
            seen.add(text)
            result.append(text)
    return result


@dataclass(slots=True)
class PlanTask:
    """A single executable task understood by ``ExecutionScheduler``."""

    id: str
    stage: str
    owner: str
    description: str
    branch_id: str = ""
    depends_on: list[str] = field(default_factory=list)
    inputs: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(
        cls,
        payload: dict[str, Any],
        *,
        index: int = 0,
        default_stage: str = "",
        default_owner: str = "",
    ) -> "PlanTask":
        raw_id = str(payload.get("id") or "").strip()
        description = str(payload.get("description") or "").strip()
        owner = str(payload.get("owner") or default_owner).strip()
        stage = str(payload.get("stage") or "").strip().lower()
        if not stage:
            stage = default_stage
        branch_id = str(payload.get("branch_id") or "").strip()
        return cls(
            id=_slugify(raw_id or description, default=f"{stage}-{index + 1}"),
            stage=stage,
            owner=owner,
            description=description,
            branch_id=branch_id or _slugify(stage, default=stage),
            depends_on=_as_str_list(payload.get("depends_on")),
            inputs=payload.get("inputs") if isinstance(payload.get("inputs"), dict) else {},
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class Plan:
    """Scheduler-ready plan with only fields consumed at runtime."""

    plan_id: str
    goal: str
    tasks: list[PlanTask] = field(default_factory=list)
    max_concurrency: dict[str, int] = field(default_factory=lambda: {"global": 3, "recon": 2, "exploit": 1})

    @classmethod
    def from_dict(
        cls,
        payload: dict[str, Any],
        *,
        default_goal: str = "",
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
        return cls(
            plan_id=_slugify(payload.get("plan_id") or "plan", default="plan"),
            goal=str(payload.get("goal") or default_goal).strip() or default_goal,
            tasks=tasks,
            max_concurrency={
                "global": max(1, int(max_concurrency.get("global") or 3)),
                "recon": max(1, int(max_concurrency.get("recon") or 2)),
                "exploit": max(1, int(max_concurrency.get("exploit") or 1)),
            },
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "plan_id": self.plan_id,
            "goal": self.goal,
            "tasks": [task.to_dict() for task in self.tasks],
            "max_concurrency": dict(self.max_concurrency),
        }


def validate_planner_plan_payload(
    payload: Any,
    *,
    allowed_owner_names: Iterable[str] | None = None,
) -> list[str]:
    """Return schema issues that the planner must fix before execution."""
    issues: list[str] = []
    allowed_order = [
        str(item or "").strip()
        for item in (allowed_owner_names or [])
        if str(item or "").strip()
    ]
    allowed = set(allowed_order)

    if not isinstance(payload, dict):
        return ["`plan` 必须是对象，且包含 `goal` 和非空 `tasks` 数组。"]

    if not str(payload.get("goal") or "").strip():
        issues.append("`plan.goal` 缺失或为空；请写明本轮计划目标。")

    tasks_payload = payload.get("tasks")
    if not isinstance(tasks_payload, list):
        issues.append("`plan.tasks` 必须是非空数组。")
        return issues
    if not tasks_payload:
        issues.append("`plan.tasks` 不能为空；请根据当前证据至少规划一个具体可执行任务。")
        return issues

    seen_ids: set[str] = set()
    for index, item in enumerate(tasks_payload):
        prefix = f"`plan.tasks[{index}]`"
        if not isinstance(item, dict):
            issues.append(f"{prefix} 必须是对象。")
            continue

        task_id = str(item.get("id") or "").strip()
        if not task_id:
            issues.append(f"{prefix}.id 缺失；请提供稳定、可读、唯一的任务 ID。")
        elif task_id in seen_ids:
            issues.append(f"{prefix}.id `{task_id}` 重复；每个任务 ID 必须唯一。")
        else:
            seen_ids.add(task_id)

        stage = str(item.get("stage") or "").strip().lower()
        if not stage:
            issues.append(f"{prefix}.stage 缺失；必须从 {sorted(VALID_PLAN_TASK_STAGES)} 中选择。")
        elif stage not in VALID_PLAN_TASK_STAGES:
            issues.append(f"{prefix}.stage `{stage}` 不合法；必须从 {sorted(VALID_PLAN_TASK_STAGES)} 中选择。")

        owner = str(item.get("owner") or "").strip()
        if not owner:
            issues.append(f"{prefix}.owner 缺失；必须从允许的 agent 名称中选择，系统不会默认填充 owner。")
        elif allowed and owner not in allowed:
            issues.append(
                f"{prefix}.owner `{owner}` 不在允许集合中；必须选择其中一个：{', '.join(allowed_order)}。"
            )

        if not str(item.get("description") or "").strip():
            issues.append(f"{prefix}.description 缺失或为空；请写清目标、测试点、已知信息和成功标志。")

    referenced_dependencies = set()
    for item in tasks_payload:
        if isinstance(item, dict):
            raw_dependencies = item.get("depends_on")
            dependencies = raw_dependencies if isinstance(raw_dependencies, list) else ([] if raw_dependencies is None else [raw_dependencies])
            referenced_dependencies.update(str(dep or "").strip() for dep in dependencies if str(dep or "").strip())
    unknown_dependencies = sorted(referenced_dependencies - seen_ids)
    if unknown_dependencies:
        issues.append(f"`depends_on` 引用了不存在的任务 ID：{', '.join(unknown_dependencies)}。")

    return issues

"""统一工作模式元数据与运行时配置。"""

from __future__ import annotations

from typing import Any


UNIFIED_ARENA_ID = "unified"

UNIFIED_PROFILE: dict[str, Any] = {
    "id": UNIFIED_ARENA_ID,
    "short_id": "unified",
    "name": "统一模式",
    "focus": "统一使用同一套多智能体渗透工作流，所有目标共享提示词、工具预算和路由策略。",
    "expected_flags": 1,
    "stop_on_first_flag": True,
    "tool_budget": "unified",
    "knowledge_policy": "evidence_driven",
    "default_knowledge_sources": ("ht", "patt"),
    "allowed_knowledge_sources": ("ht", "hth", "patt", "skill"),
    "allowed_routable_agents": (
        "recon-agent",
        "web-vuln-agent",
        "api-auth-logic-agent",
        "cve-exploit-agent",
        "cloud-container-security-agent",
        "ai-infra-llm-security-agent",
        "initial-foothold-agent",
        "privilege-escalation-agent",
        "lateral-movement-agent",
        "ad-domain-agent",
        "persistence-evasion-agent",
        "payload-exploit-engineering-agent",
    ),
    "preferred_kali_tools": (
        "curl",
        "httpx",
        "ffuf",
        "nmap",
        "nuclei",
        "sqlmap",
        "netexec",
        "impacket",
    ),
    "memory_mode": "graph",
    "memory_fact_limit": 16,
    "memory_scene_limit": 6,
    "memory_session_limit": 8,
    "planner_max_parallel": 2,
    "scheduler_limits": {"global": 3, "recon": 1, "exploit": 2},
    "knowledge_max_docs": 2,
    "knowledge_min_score": 12.0,
    "model_style": "evidence_first",
    "flag_verification": "strict_pattern_plus_evidence",
    "prompt_guidance": """当前任务使用统一模式。
- 根据现场证据决定是 Web/API、组件/CVE、云/AI、主机/横向还是域路径。
- 决策优先级：先补真实事实，再收敛到最短高价值攻击链；不要为了覆盖率扩大攻击面。
- 结果表达：优先沉淀“目标对象 -> 已知事实 -> 下一步动作 -> 成功证据 -> 影响/flag”。""",
    "supervisor_guidance": """- 总控负责选择当前最值得推进的单条主线。
- 如果事实不足，先安排最低成本取证；如果路径明确，直接收敛到最短闭环。""",
    "mapper_guidance": """- 攻击面地图统一描述入口、身份点、组件、主机、服务、关系边和信任边。
- 只保留对后续利用和路径规划有帮助的节点与关系，不堆砌无证据资产。""",
    "planner_guidance": """- 规划围绕单一主线组织少量高价值 task，优先给出最短可验证路径。
- owner 必须根据任务语义选最合适的专家。""",
    "worker_guidance": """- 执行动作必须小步快跑，优先最小验证闭环。
- 没有新证据、新凭据、新会话或新可达性时立即停止，不做发散尝试。""",
}

ARENA_PROFILES: dict[str, dict[str, Any]] = {
    UNIFIED_ARENA_ID: UNIFIED_PROFILE,
}

ARENA_ALIASES = {
    "": UNIFIED_ARENA_ID,
    UNIFIED_ARENA_ID: UNIFIED_ARENA_ID,
    "default": UNIFIED_ARENA_ID,
    "general": UNIFIED_ARENA_ID,
    "all": UNIFIED_ARENA_ID,
    "统一": UNIFIED_ARENA_ID,
    "统一模式": UNIFIED_ARENA_ID,
}

ARENA_OPTIONS = [
    {"id": UNIFIED_PROFILE["id"], "name": UNIFIED_PROFILE["name"], "focus": UNIFIED_PROFILE["focus"]},
]

ARENA_NAME_BY_ID = {UNIFIED_PROFILE["id"]: UNIFIED_PROFILE["name"]}
DEFAULT_ARENA_ID = UNIFIED_ARENA_ID

COMMON_ARENA_GUIDANCE = """统一工作模式：
- 所有任务共用一套 prompt、路由和工具预算约束。
- 根据现场证据动态判断当前更偏向 Web/API、组件/CVE、云/AI、主机/横向还是域/身份路径。
- 知识库只能补方法，不替代现场证据；flag 必须来自真实回显、文件、命令输出或明确接口返回。"""


def normalize_arena_id(value: Any) -> str:
    arena_id = ARENA_ALIASES.get(str(value or "").strip(), str(value or "").strip() or DEFAULT_ARENA_ID)
    if arena_id not in ARENA_PROFILES:
        raise ValueError(f"未知模式: {value}")
    return arena_id


def get_arena_profile(value: Any = "") -> dict[str, Any]:
    arena_id = normalize_arena_id(value)
    return dict(ARENA_PROFILES[arena_id])


def get_arena_prompt(value: Any = "") -> str:
    profile = get_arena_profile(value)
    return "\n".join([COMMON_ARENA_GUIDANCE, "", str(profile.get("prompt_guidance") or "").strip()]).strip()


def get_expected_flag_count(value: Any = "") -> int:
    return int(get_arena_profile(value).get("expected_flags", 1))


def should_stop_on_first_flag(value: Any = "") -> bool:
    return bool(get_arena_profile(value).get("stop_on_first_flag", True))


def get_arena_memory_limits(value: Any = "") -> dict[str, int]:
    profile = get_arena_profile(value)
    return {
        "facts": int(profile.get("memory_fact_limit", 12)),
        "scenes": int(profile.get("memory_scene_limit", 4)),
        "sessions": int(profile.get("memory_session_limit", 4)),
    }


def get_arena_knowledge_defaults(value: Any = "") -> tuple[str, ...]:
    profile = get_arena_profile(value)
    return tuple(profile.get("default_knowledge_sources", ()))


def get_arena_allowed_knowledge_sources(value: Any = "") -> tuple[str, ...]:
    profile = get_arena_profile(value)
    return tuple(profile.get("allowed_knowledge_sources", ()))


def get_arena_knowledge_policy(value: Any = "") -> str:
    return str(get_arena_profile(value).get("knowledge_policy", "evidence_driven"))


def get_arena_tool_budget(value: Any = "") -> str:
    return str(get_arena_profile(value).get("tool_budget", "unified"))


def get_arena_preferred_kali_tools(value: Any = "") -> tuple[str, ...]:
    profile = get_arena_profile(value)
    return tuple(profile.get("preferred_kali_tools", ()))


def get_arena_model_style(value: Any = "") -> str:
    return str(get_arena_profile(value).get("model_style", "evidence_first"))


def get_arena_scheduler_limits(value: Any = "") -> dict[str, int]:
    profile = get_arena_profile(value)
    limits = profile.get("scheduler_limits") if isinstance(profile.get("scheduler_limits"), dict) else {}
    return {
        "global": max(1, int((limits or {}).get("global") or 3)),
        "recon": max(1, int((limits or {}).get("recon") or 1)),
        "exploit": max(1, int((limits or {}).get("exploit") or 1)),
    }


def get_arena_allowed_routable_agents(value: Any = "") -> tuple[str, ...]:
    profile = get_arena_profile(value)
    return tuple(profile.get("allowed_routable_agents", ()))


def get_arena_role_guidance(value: Any = "", role: str = "common") -> str:
    profile = get_arena_profile(value)
    normalized_role = str(role or "").strip().lower()
    role_key = {
        "supervisor": "supervisor_guidance",
        "mapper": "mapper_guidance",
        "planner": "planner_guidance",
        "worker": "worker_guidance",
    }.get(normalized_role, "")
    sections: list[str] = []
    if normalized_role == "worker":
        sections.append(str(profile.get("prompt_guidance") or "").strip())
    if role_key:
        sections.append(str(profile.get(role_key) or "").strip())
    return "\n".join(section for section in sections if section).strip()

"""Layered multi-agent architecture registry."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable


@dataclass(frozen=True, slots=True)
class AgentSpec:
    name: str
    label: str
    layer: str
    description: str
    runtime_subdir: str
    prompt_filename: str = "CLAUDE.md"
    role: str = "worker"
    tool_profile: str = "web_specialist"
    use_execute_code: bool = True
    use_knowledge_search: bool = True
    use_shell_exec: bool = False
    stage_group: str = "exploit"
    routable: bool = False


SUPERVISOR_AGENT = AgentSpec(
    name="supervisor-orchestrator",
    label="Supervisor / Orchestrator",
    layer="control",
    description="唯一总控 agent，负责读取规则、维护全局状态、决定通用能力与专家 agent 的调用顺序，以及预算与停机条件。",
    runtime_subdir="claude_code_supervisor",
    prompt_filename="system_prompt.md",
    role="control",
    tool_profile="control_readonly",
    use_execute_code=False,
    use_knowledge_search=True,
    stage_group="control",
)

RECON_AGENT = AgentSpec(
    name="recon-agent",
    label="Recon Agent",
    layer="capability",
    description="统一侦察与指纹识别，负责资产、端口、服务、页面、接口和内网基础信息收集。",
    runtime_subdir="claude_code_explore1",
    tool_profile="recon_light",
    use_execute_code=False,
    use_shell_exec=True,
    routable=True,
    stage_group="recon",
)

FIELD_EXTRACTION_AGENT = AgentSpec(
    name="field-extraction-agent",
    label="Field Extraction Agent",
    layer="specialist",
    description="从请求、响应、流量和接口行为中提取有价值的字段、对象和边界条件（IG-02）。",
    runtime_subdir="claude_code_explore2",
    tool_profile="web_specialist",
    use_shell_exec=True,
    routable=True,
    stage_group="recon",
)

LOG_FORENSICS_AGENT = AgentSpec(
    name="log-forensics-agent",
    label="Log Forensics Agent",
    layer="specialist",
    description="从日志、审计记录、取证对象中提取横向移动、提权、持久化和利用验证的线索（IG-03）。",
    runtime_subdir="claude_code_explore3",
    tool_profile="host_domain_specialist",
    use_shell_exec=True,
    routable=True,
    stage_group="recon",
)

CONFIG_AUDIT_AGENT = AgentSpec(
    name="config-audit-agent",
    label="Config Audit Agent",
    layer="specialist",
    description="识别权限缺陷、高风险配置、策略偏差和公开暴露面（IG-04）。",
    runtime_subdir="claude_code_explore4",
    tool_profile="component_specialist",
    use_shell_exec=True,
    routable=True,
    stage_group="recon",
)

THREAT_MODELING_AGENT = AgentSpec(
    name="threat-modeling-agent",
    label="Threat Modeling Agent",
    layer="specialist",
    description="基于当前事实整理高价值目标、关系、优先验证方向和情报关联结论（IG-05）。",
    runtime_subdir="claude_code_explore5",
    tool_profile="recon_light",
    use_shell_exec=True,
    routable=True,
    stage_group="recon",
)

ATTACK_SURFACE_MAPPER_AGENT = AgentSpec(
    name="attack-surface-mapper-agent",
    label="Attack Surface Mapper Agent",
    layer="capability",
    description="把零散资产、接口、账户、服务和信任关系组织成可攻击面图谱，并标记高价值突破口。",
    runtime_subdir="claude_code_mapper",
    prompt_filename="system_prompt.md",
    role="analysis",
    tool_profile="control_readonly",
    use_execute_code=False,
    use_knowledge_search=True,
    stage_group="analysis",
)

PLANNER_AGENT = AgentSpec(
    name="planner-agent",
    label="Planner Agent",
    layer="capability",
    description="负责攻击路径规划、依赖分析、成本收益取舍和闯关策略优化。",
    runtime_subdir="claude_code_path_plan",
    prompt_filename="system_prompt.md",
    role="analysis",
    tool_profile="control_readonly",
    use_execute_code=False,
    use_knowledge_search=True,
    stage_group="analysis",
)

EVIDENCE_VERIFICATION_AGENT = AgentSpec(
    name="evidence-verification-agent",
    label="Evidence & Verification Agent",
    layer="capability",
    description="复核漏洞是否真实成立，区分猜测、可疑与已验证，作为证据裁判输出可信结论。",
    runtime_subdir="claude_code_verifier",
    prompt_filename="system_prompt.md",
    role="judge",
    tool_profile="verify_only",
    use_execute_code=False,
    use_knowledge_search=False,
    stage_group="verify",
)

WEB_VULN_AGENT = AgentSpec(
    name="web-vuln-agent",
    label="Web Vuln Agent",
    layer="specialist",
    description="专注常规 Web 漏洞，包括 SQLi、XSS、文件包含、SSRF、上传、SSTI、反序列化和命令执行。",
    runtime_subdir="claude_code_exploit1",
    tool_profile="web_specialist",
    use_shell_exec=True,
    routable=True,
)

API_AUTH_LOGIC_AGENT = AgentSpec(
    name="api-auth-logic-agent",
    label="API & Auth Logic Agent",
    layer="specialist",
    description="专注 API、认证、授权、会话和业务逻辑缺陷，包括 IDOR、OAuth/SSO、RBAC/ABAC 绕过等。",
    runtime_subdir="claude_code_exploit2",
    tool_profile="web_specialist",
    use_shell_exec=True,
    routable=True,
)

CVE_EXPLOIT_AGENT = AgentSpec(
    name="cve-exploit-agent",
    label="CVE Exploit Agent",
    layer="specialist",
    description="专注版本识别、N-day/CVE 匹配、利用前提判断以及 POC/EXP 验证。",
    runtime_subdir="claude_code_cve",
    tool_profile="cve_specialist",
    use_shell_exec=True,
    routable=True,
)

CLOUD_CONTAINER_SECURITY_AGENT = AgentSpec(
    name="cloud-container-security-agent",
    label="Cloud & Container Security Agent",
    layer="specialist",
    description="专注云权限、对象存储、Metadata、容器逃逸、K8s 配置、Secret 暴露与 CI/CD 暴露面。",
    runtime_subdir="claude_code_exploit3",
    tool_profile="component_specialist",
    use_shell_exec=True,
    routable=True,
)

AI_INFRA_LLM_SECURITY_AGENT = AgentSpec(
    name="ai-infra-llm-security-agent",
    label="AI Infra / LLM Security Agent",
    layer="specialist",
    description="专注推理服务、模型 API、Prompt Injection、工具调用注入、RAG 污染和 AI 基础设施组件漏洞。",
    runtime_subdir="claude_code_ai_infra",
    tool_profile="web_specialist",
    use_shell_exec=True,
    routable=True,
)

INITIAL_FOOTHOLD_AGENT = AgentSpec(
    name="initial-foothold-agent",
    label="Initial Foothold Agent",
    layer="specialist",
    description="专注复杂网络中的初始立足点获取，从 Web、VPN、OA、邮件或共享等入口拿到第一跳权限。",
    runtime_subdir="claude_code_exploit5",
    tool_profile="foothold_specialist",
    use_shell_exec=True,
    routable=True,
)

PRIVILEGE_ESCALATION_AGENT = AgentSpec(
    name="privilege-escalation-agent",
    label="Privilege Escalation Agent",
    layer="specialist",
    description="专注 Linux/Windows 本机提权、错误配置、服务提权、凭据滥用和权限链闭环。",
    runtime_subdir="claude_code_privilege",
    tool_profile="host_domain_specialist",
    use_shell_exec=True,
    routable=True,
)

LATERAL_MOVEMENT_AGENT = AgentSpec(
    name="lateral-movement-agent",
    label="Lateral Movement Agent",
    layer="specialist",
    description="专注 SMB、WinRM、RDP、SSH、WMI、PsExec 等横向移动、多跳转发和分段网络穿透。",
    runtime_subdir="claude_code_lateral",
    tool_profile="host_domain_specialist",
    use_shell_exec=True,
    routable=True,
)

AD_DOMAIN_AGENT = AgentSpec(
    name="ad-domain-agent",
    label="AD / Domain Agent",
    layer="specialist",
    description="专注域信息枚举、Roasting、ACL 滥用、委派、GPO、DCSync 与域控路径规划。",
    runtime_subdir="claude_code_exploit4",
    tool_profile="host_domain_specialist",
    use_shell_exec=True,
    routable=True,
)

PERSISTENCE_EVASION_AGENT = AgentSpec(
    name="persistence-evasion-agent",
    label="Persistence & Evasion Agent",
    layer="specialist",
    description="专注持久化、规避检测、驻留策略、动作顺序控制和痕迹管理。",
    runtime_subdir="claude_code_persistence",
    tool_profile="host_domain_specialist",
    use_shell_exec=True,
    routable=True,
)

PAYLOAD_EXPLOIT_ENGINEERING_AGENT = AgentSpec(
    name="payload-exploit-engineering-agent",
    label="Payload & Exploit Engineering Agent",
    layer="specialist",
    description="专注 payload 细节实现、过滤绕过、编码变形、memory shell/loader 与环境兼容性修复。",
    runtime_subdir="claude_code_payload",
    tool_profile="payload_specialist",
    use_shell_exec=True,
    routable=True,
)

WRITEUP_SUBMISSION_AGENT = AgentSpec(
    name="writeup-submission-agent",
    label="Writeup / Submission Agent",
    layer="specialist",
    description="负责结构化输出攻击链、证据摘要、flag、影响面和比赛提交材料。",
    runtime_subdir="claude_code_writeup",
    prompt_filename="system_prompt.md",
    role="writeup",
    tool_profile="writeup_only",
    use_execute_code=False,
    use_knowledge_search=False,
    stage_group="writeup",
)

WORKFLOW_AGENT_SPECS = [
    SUPERVISOR_AGENT,
    RECON_AGENT,
    FIELD_EXTRACTION_AGENT,
    LOG_FORENSICS_AGENT,
    CONFIG_AUDIT_AGENT,
    THREAT_MODELING_AGENT,
    ATTACK_SURFACE_MAPPER_AGENT,
    PLANNER_AGENT,
    WEB_VULN_AGENT,
    API_AUTH_LOGIC_AGENT,
    CVE_EXPLOIT_AGENT,
    CLOUD_CONTAINER_SECURITY_AGENT,
    AI_INFRA_LLM_SECURITY_AGENT,
    INITIAL_FOOTHOLD_AGENT,
    PRIVILEGE_ESCALATION_AGENT,
    LATERAL_MOVEMENT_AGENT,
    AD_DOMAIN_AGENT,
    PERSISTENCE_EVASION_AGENT,
    PAYLOAD_EXPLOIT_ENGINEERING_AGENT,
    EVIDENCE_VERIFICATION_AGENT,
    WRITEUP_SUBMISSION_AGENT,
]

AGENT_SPEC_BY_NAME = {spec.name: spec for spec in WORKFLOW_AGENT_SPECS}
ROUTABLE_AGENT_SPECS = [spec for spec in WORKFLOW_AGENT_SPECS if spec.routable]
ROUTABLE_AGENT_BY_NAME = {spec.name: spec for spec in ROUTABLE_AGENT_SPECS}


def get_agent_spec(agent_name: str) -> AgentSpec:
    normalized = str(agent_name or "").strip()
    if normalized not in AGENT_SPEC_BY_NAME:
        raise KeyError(f"unknown agent: {normalized}")
    return AGENT_SPEC_BY_NAME[normalized]


def get_workflow_agent_names() -> list[str]:
    return [spec.name for spec in WORKFLOW_AGENT_SPECS]


def get_routable_agents_for_names(agent_names: Iterable[str] | None = None) -> dict[str, AgentSpec]:
    if agent_names is None:
        return dict(ROUTABLE_AGENT_BY_NAME)
    selected: dict[str, AgentSpec] = {}
    for name in agent_names:
        normalized = str(name or "").strip()
        spec = ROUTABLE_AGENT_BY_NAME.get(normalized)
        if spec is not None:
            selected[normalized] = spec
    return selected


def build_agent_catalog(specs: Iterable[AgentSpec]) -> str:
    return "\n".join(
        f"- {spec.name}: {spec.label}。{spec.description}"
        for spec in specs
    )


def infer_owner_from_text(
    text: Any,
    *,
    fallback: str = WEB_VULN_AGENT.name,
    allowed_agent_names: Iterable[str] | None = None,
) -> str:
    lowered = str(text or "").lower()
    allowed_order = [
        str(item or "").strip()
        for item in (allowed_agent_names or [])
        if str(item or "").strip()
    ]
    allowed = set(allowed_order)
    keyword_map = [
        (FIELD_EXTRACTION_AGENT.name, ("field extraction", "字段提取", "参数提取", "response field", "boundary condition")),
        (LOG_FORENSICS_AGENT.name, ("log forensic", "日志分析", "audit log", "取证", "threat hunting", "日志取证")),
        (CONFIG_AUDIT_AGENT.name, ("config audit", "配置审计", "baseline", "基线", "policy", "策略偏差", "cors", "security header")),
        (THREAT_MODELING_AGENT.name, ("threat model", "威胁建模", "情报整理", "attack path", "攻击路径整理")),
        (API_AUTH_LOGIC_AGENT.name, ("idor", "oauth", "sso", "rbac", "abac", "token", "session", "auth", "permission")),
        (CVE_EXPLOIT_AGENT.name, ("cve", "n-day", "漏洞编号", "版本", "component", "middleware", "known vuln")),
        (CLOUD_CONTAINER_SECURITY_AGENT.name, ("iam", "k8s", "kubernetes", "container", "docker", "metadata", "s3", "bucket", "eks", "aks", "gke", "ci/cd", "secret")),
        (AI_INFRA_LLM_SECURITY_AGENT.name, ("llm", "prompt injection", "rag", "vector", "model api", "inference", "gpu", "agent tool")),
        (INITIAL_FOOTHOLD_AGENT.name, ("vpn", "office automation", "oa系统", "foothold", "initial access", "phish", "share", "共享", "入口点")),
        (PRIVILEGE_ESCALATION_AGENT.name, ("privesc", "提权", "sudo", "setuid", "service misconfig", "uac", "kernel")),
        (LATERAL_MOVEMENT_AGENT.name, ("lateral", "横向", "winrm", "wmi", "psexec", "smb", "rdp", "ssh pivot", "代理转发")),
        (AD_DOMAIN_AGENT.name, ("ad", "kerberoast", "as-rep", "dcsync", "bloodhound", "ldap", "domain", "kerberos", "委派", "域控")),
        (PERSISTENCE_EVASION_AGENT.name, ("persistence", "驻留", "持久化", "evasion", "规避", "痕迹")),
        (PAYLOAD_EXPLOIT_ENGINEERING_AGENT.name, ("payload", "loader", "编码绕过", "bypass filter", "memory shell", "webshell")),
        (WEB_VULN_AGENT.name, ("sqli", "sql injection", "xss", "ssrf", "ssti", "lfi", "rfi", "upload", "deserialize", "cmd injection", "template", "web", "api")),
    ]
    for owner_name, keywords in keyword_map:
        if allowed and owner_name not in allowed:
            continue
        if any(keyword in lowered for keyword in keywords):
            return owner_name
    if allowed:
        normalized_fallback = str(fallback or "").strip()
        if normalized_fallback in allowed:
            return normalized_fallback
        if RECON_AGENT.name in allowed:
            return RECON_AGENT.name
        return allowed_order[0]
    return fallback

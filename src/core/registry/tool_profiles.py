"""Agent-level tool profiles for sandbox execute_code sessions."""

from __future__ import annotations

from dataclasses import dataclass

from src.core.registry.agents import AGENT_SPEC_BY_NAME, AgentSpec


@dataclass(frozen=True, slots=True)
class ToolProfile:
    name: str
    description: str
    capabilities: tuple[str, ...]
    allow_terminal: bool = False


TOOL_PROFILES: dict[str, ToolProfile] = {
    "control_readonly": ToolProfile(
        name="control_readonly",
        description="Read-only planning profile for supervisor and analysis agents.",
        capabilities=(),
        allow_terminal=False,
    ),
    "recon_light": ToolProfile(
        name="recon_light",
        description="Low-noise recon profile with HTTP, scan and terminal helpers.",
        capabilities=("http_ops", "scan_ops"),
        allow_terminal=True,
    ),
    "web_specialist": ToolProfile(
        name="web_specialist",
        description="Web/API specialist profile with HTTP, scanning, payload and terminal helpers.",
        capabilities=("http_ops", "scan_ops", "payload_ops", "oob_ops"),
        allow_terminal=True,
    ),
    "component_specialist": ToolProfile(
        name="component_specialist",
        description="Component/CVE/cloud profile with HTTP, scan and OOB helpers.",
        capabilities=("http_ops", "scan_ops", "oob_ops"),
        allow_terminal=True,
    ),
    "cve_specialist": ToolProfile(
        name="cve_specialist",
        description="CVE/N-day profile with HTTP, scan, payload encoding and OOB helpers.",
        capabilities=("http_ops", "scan_ops", "payload_ops", "oob_ops"),
        allow_terminal=True,
    ),
    "foothold_specialist": ToolProfile(
        name="foothold_specialist",
        description="Initial access profile with HTTP, scan, AD and OOB helpers for network entry.",
        capabilities=("http_ops", "scan_ops", "ad_ops", "oob_ops"),
        allow_terminal=True,
    ),
    "host_domain_specialist": ToolProfile(
        name="host_domain_specialist",
        description="Host/domain specialist profile with AD, scan and OOB helpers.",
        capabilities=("scan_ops", "ad_ops", "oob_ops"),
        allow_terminal=True,
    ),
    "payload_specialist": ToolProfile(
        name="payload_specialist",
        description="Payload engineering profile with payload, scan, HTTP and callback helpers.",
        capabilities=("payload_ops", "oob_ops", "http_ops", "scan_ops"),
        allow_terminal=True,
    ),
    "writeup_only": ToolProfile(
        name="writeup_only",
        description="Writeup/submission profile without active execution helpers.",
        capabilities=(),
        allow_terminal=False,
    ),
}

DEFAULT_TOOL_PROFILE = "web_specialist"


def get_tool_profile(profile_name: str) -> ToolProfile:
    normalized = str(profile_name or "").strip() or DEFAULT_TOOL_PROFILE
    if normalized not in TOOL_PROFILES:
        raise KeyError(f"unknown tool profile: {normalized}")
    return TOOL_PROFILES[normalized]


def get_agent_tool_profile(agent_name: str) -> ToolProfile:
    normalized = str(agent_name or "").strip()
    spec: AgentSpec | None = AGENT_SPEC_BY_NAME.get(normalized)
    if spec is None:
        raise KeyError(f"unknown agent: {normalized}")
    return get_tool_profile(spec.tool_profile)


def build_execute_code_env(agent_name: str, profile_name: str = "") -> dict[str, str]:
    profile = get_tool_profile(profile_name or get_agent_tool_profile(agent_name).name)
    return {
        "SANDBOX_TOOL_PROFILE": profile.name,
        "SANDBOX_ALLOWED_CAPABILITIES": ",".join(profile.capabilities),
        "SANDBOX_ALLOW_TERMINAL": "1" if profile.allow_terminal else "0",
    }

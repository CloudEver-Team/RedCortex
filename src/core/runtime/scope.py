"""Authorization and target-scope checks for automated penetration workflows."""

from __future__ import annotations

import fnmatch
import ipaddress
import os
import re
from dataclasses import dataclass
from ipaddress import IPv4Network, IPv6Network
from typing import Any
from urllib.parse import urlparse

from src.core.parsing import parse_str_tuple

DEFAULT_ALLOWED_CIDRS = (
    "127.0.0.0/8",
    "10.0.0.0/8",
    "172.16.0.0/12",
    "192.168.0.0/16",
    "169.254.0.0/16",
    "::1/128",
    "fc00::/7",
    "fe80::/10",
)
DEFAULT_ALLOWED_HOSTS = ("localhost", "*.local", "*.internal")
URL_RE = re.compile(r"(?P<url>https?://[^\s<>'\")]+)", re.IGNORECASE)
IPV4_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")


class ScopeViolation(ValueError):
    """Raised when a requested target is outside the authorized scope."""


@dataclass(frozen=True)
class ScopePolicy:
    """Declarative allow-list for targets that the automation is allowed to touch."""

    allow_public_targets: bool = False
    allowed_cidrs: tuple[str, ...] = DEFAULT_ALLOWED_CIDRS
    allowed_hosts: tuple[str, ...] = DEFAULT_ALLOWED_HOSTS


def _bool_from_any(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _policy_from_settings() -> ScopePolicy:
    """Build the active policy from config.yml, with environment variables taking precedence.

    The import is intentionally delayed to avoid a module cycle: ``config`` imports small parsing
    helpers, while the web/orchestrator layers import this guard after settings are initialized.
    """
    try:
        from src.core.config import SETTINGS

        raw = getattr(SETTINGS, "_yaml", {}).get("scope", {})
    except Exception:
        raw = {}
    if not isinstance(raw, dict):
        raw = {}

    env_cidrs = parse_str_tuple(os.getenv("PENTEST_ALLOWED_CIDRS", ""))
    env_hosts = parse_str_tuple(os.getenv("PENTEST_ALLOWED_HOSTS", ""))
    allow_public = _bool_from_any(
        os.getenv("PENTEST_ALLOW_PUBLIC_TARGETS", None),
        default=_bool_from_any(raw.get("allow_public_targets"), False),
    )
    return ScopePolicy(
        allow_public_targets=allow_public,
        allowed_cidrs=env_cidrs or parse_str_tuple(raw.get("allowed_cidrs")) or DEFAULT_ALLOWED_CIDRS,
        allowed_hosts=env_hosts or parse_str_tuple(raw.get("allowed_hosts")) or DEFAULT_ALLOWED_HOSTS,
    )


def _networks(cidrs: tuple[str, ...]) -> tuple[IPv4Network | IPv6Network, ...]:
    networks = []
    for cidr in cidrs:
        try:
            networks.append(ipaddress.ip_network(str(cidr), strict=False))
        except ValueError:
            continue
    return tuple(networks)


def _normalize_host(host: str) -> str:
    text = str(host or "").strip().lower().strip("[]")
    if "@" in text:
        text = text.rsplit("@", 1)[-1]
    if ":" in text and text.count(":") == 1:
        text = text.split(":", 1)[0]
    return text.strip(".")


def extract_target_hosts(target_text: str) -> tuple[str, ...]:
    """Extract URL hosts and IP literals from free-form task text.

    Manual tasks often contain a short paragraph rather than a single URL. Keeping this parser
    conservative lets users describe a lab normally while still catching explicit public targets.
    """
    target = str(target_text or "")
    hosts: list[str] = []
    seen: set[str] = set()
    for match in URL_RE.finditer(target):
        parsed = urlparse(match.group("url"))
        host = _normalize_host(parsed.hostname or "")
        if host and host not in seen:
            seen.add(host)
            hosts.append(host)
    for match in IPV4_RE.finditer(target):
        host = _normalize_host(match.group(0))
        if host and host not in seen:
            seen.add(host)
            hosts.append(host)
    return tuple(hosts)


def _host_allowed_by_pattern(host: str, patterns: tuple[str, ...]) -> bool:
    return any(fnmatch.fnmatch(host, str(pattern).strip().lower()) for pattern in patterns if str(pattern).strip())


def validate_target_scope(target_text: str, policy: ScopePolicy | None = None) -> None:
    """Validate that explicit targets are within the configured authorized scope.

    This is a guardrail, not a permission system. It prevents accidental public scanning by default,
    while allowing CTF/lab workflows to keep using private IPs and Docker-style single-label hosts.
    """
    active_policy = policy or _policy_from_settings()
    if active_policy.allow_public_targets:
        return

    networks = _networks(active_policy.allowed_cidrs)
    denied: list[str] = []
    for host in extract_target_hosts(target_text):
        if _host_allowed_by_pattern(host, active_policy.allowed_hosts):
            continue
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            # Single-label names are common in CTF/docker networks; FQDNs require an allow-list.
            if "." not in host:
                continue
            denied.append(host)
            continue
        if not any(ip in network for network in networks):
            denied.append(host)

    if denied:
        allowed_hint = ", ".join(active_policy.allowed_cidrs + active_policy.allowed_hosts)
        raise ScopeViolation(
            "目标超出授权范围: "
            + ", ".join(sorted(denied))
            + f"。如确有授权，请设置 PENTEST_ALLOW_PUBLIC_TARGETS=1 或加入 allow-list。当前 allow-list: {allowed_hint}"
        )

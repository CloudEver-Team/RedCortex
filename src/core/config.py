"""统一配置入口：从 config.yml + .env 读取模型、竞赛和运行参数。"""

from __future__ import annotations

import logging
import os
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from src.core.parsing import parse_int_tuple
from src.core.project_paths import PROJECT_ROOT

logger = logging.getLogger(__name__)
ENV_REF_RE = re.compile(r"^\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-(.*))?\}$")


def load_project_env() -> None:
    env_file = PROJECT_ROOT / ".env"
    if env_file.is_file():
        load_dotenv(env_file)


def _read_int_env(name: str, default_value: int) -> int:
    raw_value = os.getenv(name, "").strip()
    if not raw_value:
        return default_value
    try:
        return int(raw_value)
    except ValueError:
        return default_value


def _read_float_env(name: str, default_value: float) -> float:
    raw_value = os.getenv(name, "").strip()
    if not raw_value:
        return default_value
    try:
        return float(raw_value)
    except ValueError:
        return default_value


def _read_config_string(value: Any, *, env_var: str = "", default: str = "") -> str:
    """Resolve a string setting from explicit env var, ``${ENV:-fallback}``, or raw YAML.

    This keeps committed configuration safe for open source: ``config.yml`` can describe which
    variable to use without containing the secret itself.
    """
    env_name = str(env_var or "").strip()
    if env_name:
        env_value = os.getenv(env_name, "").strip()
        if env_value:
            return env_value
    text = str(value or "").strip()
    match = ENV_REF_RE.match(text)
    if match:
        name, fallback = match.groups()
        return os.getenv(name, str(fallback or "")).strip()
    return text or default


# ---------------------------------------------------------------------------
# config.yml loader
# ---------------------------------------------------------------------------

def _deep_merge_dict(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Recursively merge local config values over the committed defaults."""
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge_dict(merged[key], value)
        else:
            merged[key] = value
    return merged


def _load_yaml_file(config_path: Path) -> dict[str, Any]:
    if not config_path.is_file():
        return {}
    try:
        import yaml  # type: ignore

        with open(config_path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f)
        return data if isinstance(data, dict) else {}
    except ImportError:
        logger.warning("PyYAML not installed; config.yml will be ignored. pip install pyyaml")
        return {}
    except Exception as e:
        logger.warning("Failed to load config file %s: %s", config_path, e)
        return {}


def _load_yaml_config() -> dict[str, Any]:
    """Load committed defaults plus optional local override from the project root."""
    base = _load_yaml_file(PROJECT_ROOT / "config.yml")
    local = _load_yaml_file(PROJECT_ROOT / "config.local.yml")
    return _deep_merge_dict(base, local) if local else base


# ---------------------------------------------------------------------------
# Model Pool
# ---------------------------------------------------------------------------

@dataclass
class ModelPoolEntry:
    id: str
    base_url: str
    api_key: str
    model: str
    thinking: bool = False
    priority: int = 1
    max_concurrent: int = 20
    api_format: str = "openai"  # "openai" or "anthropic"
    _active_count: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)


@dataclass
class ChallengeOverride:
    """Per-challenge configuration override."""
    bootstrap_writeups: list[dict[str, str]] = field(default_factory=list)
    tips: list[str] = field(default_factory=list)


@dataclass
class ModelAssignment:
    """Maps agent roles to model pool entry IDs."""
    decision: str = ""   # Supervisor/Planner/Mapper
    worker: str = ""     # All Worker agents
    default: str = ""    # Fallback


@dataclass
class DifficultyParams:
    initial_rounds: int = 3
    initial_commands: int = 32
    max_rounds: int = 6
    max_commands: int = 64


@dataclass
class ParallelSettings:
    default_agents_per_challenge: int = 1
    max_agents_per_challenge: int = 2
    max_total_concurrent: int = 6
    max_instances: int = 3
    max_retries: int = 1


@dataclass
class CompetitionSettings:
    enabled: bool = False
    server: str = ""
    token: str = ""
    start_delay_min: int = 0
    duration_min: int = 0
    challenge_timeout_min: int = 30
    flag_bonus_min: int = 20
    order: str = "easy_first"  # easy_first / hard_first / platform
    max_parallel: int = 3
    target_levels: tuple[int, ...] = ()
    priority_levels: tuple[int, ...] = ()


@dataclass
class AgentDefaults:
    initial_rounds: int = 3
    initial_commands: int = 32
    command_timeout_sec: int = 60
    llm_timeout_sec: int = 240
    llm_max_retries: int = 10
    llm_max_turns: int = 30
    stdout_limit: int = 10000
    round_timeout_sec: int = 1200
    knowledge_top_k: int = 3
    max_rounds_ceiling: int = 6
    max_commands_ceiling: int = 72
    difficulty_params: dict[str, DifficultyParams] = field(default_factory=dict)

    def get_difficulty_params(self, difficulty: str) -> DifficultyParams:
        return self.difficulty_params.get(difficulty, DifficultyParams())


@dataclass
class ContextLimits:
    """Token budget and sliding window parameters."""
    model_context_windows: dict[str, int] = field(default_factory=lambda: {"default": 128_000})
    budget_ratio: float = 0.75
    max_messages: int = 24
    max_estimated_tokens: int = 40_000
    keep_recent_turns: int = 8
    memory_export_max_chars: int = 2000

    def get_context_window(self, model: str) -> int:
        return self.model_context_windows.get(model, self.model_context_windows.get("default", 128_000))

    def get_budget_tokens(self, model: str) -> int:
        return int(self.get_context_window(model) * self.budget_ratio)


# ---------------------------------------------------------------------------
# Global settings singleton
# ---------------------------------------------------------------------------

class Settings:
    """Central settings loaded from config.yml + .env fallback."""

    def __init__(self) -> None:
        self._yaml: dict[str, Any] = {}
        self.model_pool: list[ModelPoolEntry] = []
        self.model_assignment = ModelAssignment()
        self.competition = CompetitionSettings()
        self.agent_defaults = AgentDefaults()
        self.parallel = ParallelSettings()
        self.context_limits = ContextLimits()
        self.challenge_overrides: dict[str, ChallengeOverride] = {}
        self.reload()

    def reload(self) -> None:
        self._yaml = _load_yaml_config()
        self._load_model_pool()
        self._load_model_assignment()
        self._load_competition()
        self._load_agent_defaults()
        self._load_parallel()
        self._load_challenge_overrides()
        self._load_context_limits()

    def _load_model_pool(self) -> None:
        raw = self._yaml.get("model_pool") or []
        if not isinstance(raw, list):
            raw = []
        self.model_pool = []
        env_api_key = os.getenv("TOKENHUB_API_KEY", "").strip()
        for entry in raw:
            if not isinstance(entry, dict):
                continue
            api_key = (
                _read_config_string(entry.get("api_key"), env_var=str(entry.get("api_key_env") or ""))
                or env_api_key
            )
            self.model_pool.append(ModelPoolEntry(
                id=str(entry.get("id", "default")),
                base_url=_read_config_string(entry.get("base_url"), env_var=str(entry.get("base_url_env") or "")),
                api_key=api_key,
                model=_read_config_string(entry.get("model"), env_var=str(entry.get("model_env") or "")),
                thinking=bool(entry.get("thinking", False)),
                priority=int(entry.get("priority", 1)),
                max_concurrent=int(entry.get("max_concurrent", 20)),
                api_format=str(entry.get("format", "openai")).strip().lower(),
            ))
        self.model_pool.sort(key=lambda m: m.priority)

    def _load_model_assignment(self) -> None:
        raw = self._yaml.get("model_assignment") or {}
        if not isinstance(raw, dict):
            raw = {}
        self.model_assignment = ModelAssignment(
            decision=str(raw.get("decision", "")).strip(),
            worker=str(raw.get("worker", "")).strip(),
            default=str(raw.get("default", "")).strip(),
        )

    def _load_competition(self) -> None:
        raw = self._yaml.get("competition") or {}
        if not isinstance(raw, dict):
            raw = {}
        env_server = os.getenv("COMPETITION_SERVER_URL", "").strip()
        env_token = os.getenv("COMPETITION_AGENT_TOKEN", "").strip()
        # 支持 [3, 4] 或 "3,4"，非法项会被忽略。
        levels = parse_int_tuple(raw.get("target_levels", ()))
        prio_levels = parse_int_tuple(raw.get("priority_levels", ()))

        self.competition = CompetitionSettings(
            enabled=bool(raw.get("enabled", False)),
            server=_read_config_string(raw.get("server"), env_var=str(raw.get("server_env") or ""), default=env_server),
            token=_read_config_string(raw.get("token"), env_var=str(raw.get("token_env") or ""), default=env_token),
            start_delay_min=int(raw.get("start_delay_min", 0)),
            duration_min=int(raw.get("duration_min", 0)),
            challenge_timeout_min=int(raw.get("challenge_timeout_min", 30)),
            flag_bonus_min=int(raw.get("flag_bonus_min", 20)),
            order=str(raw.get("order", "easy_first")).strip(),
            max_parallel=int(raw.get("max_parallel", 3)),
            target_levels=levels,
            priority_levels=prio_levels,
        )

    def _load_agent_defaults(self) -> None:
        raw = self._yaml.get("agent_defaults") or {}
        if not isinstance(raw, dict):
            raw = {}
        diff_raw = raw.get("difficulty_params") or {}
        diff_params = {}
        for key in ("easy", "medium", "hard"):
            d = diff_raw.get(key) or {}
            if isinstance(d, dict):
                diff_params[key] = DifficultyParams(
                    initial_rounds=int(d.get("initial_rounds", 3)),
                    initial_commands=int(d.get("initial_commands", 32)),
                    max_rounds=int(d.get("max_rounds", 6)),
                    max_commands=int(d.get("max_commands", 64)),
                )
        self.agent_defaults = AgentDefaults(
            initial_rounds=int(raw.get("initial_rounds", 3)),
            initial_commands=int(raw.get("initial_commands", 32)),
            command_timeout_sec=int(raw.get("command_timeout_sec", 60)),
            llm_timeout_sec=int(raw.get("llm_timeout_sec", 240)),
            llm_max_retries=int(raw.get("llm_max_retries", 10)),
            llm_max_turns=int(raw.get("llm_max_turns", 30)),
            stdout_limit=int(raw.get("stdout_limit", 10000)),
            round_timeout_sec=int(raw.get("round_timeout_sec", 1200)),
            knowledge_top_k=int(raw.get("knowledge_top_k", 3)),
            max_rounds_ceiling=int(raw.get("max_rounds_ceiling", 6)),
            max_commands_ceiling=int(raw.get("max_commands_ceiling", 72)),
            difficulty_params=diff_params,
        )

    def _load_parallel(self) -> None:
        raw = self._yaml.get("parallel") or {}
        if not isinstance(raw, dict):
            raw = {}
        self.parallel = ParallelSettings(
            default_agents_per_challenge=int(raw.get("default_agents_per_challenge", 1)),
            max_agents_per_challenge=int(raw.get("max_agents_per_challenge", 2)),
            max_total_concurrent=int(raw.get("max_total_concurrent", 6)),
            max_instances=int(raw.get("max_instances", 3)),
            max_retries=int(raw.get("max_retries", 1)),
        )

    def _load_challenge_overrides(self) -> None:
        raw = self._yaml.get("challenge_overrides") or {}
        if not isinstance(raw, dict):
            self.challenge_overrides = {}
            return
        result: dict[str, ChallengeOverride] = {}
        for code, ov in raw.items():
            if not isinstance(ov, dict):
                continue
            # Parse bootstrap_writeups
            raw_writeups = ov.get("bootstrap_writeups", [])
            writeups: list[dict[str, str]] = []
            if isinstance(raw_writeups, list):
                for item in raw_writeups:
                    if not isinstance(item, dict):
                        continue
                    title = (
                        str(item.get("title", "")).strip()
                        or str(item.get("label", "")).strip()
                        or str(item.get("name", "")).strip()
                    )
                    writeup = str(item.get("writeup", "")).strip()
                    if not writeup:
                        continue
                    writeups.append({"title": title, "writeup": writeup})
            # Parse tips
            raw_tips = ov.get("tips", [])
            tips: list[str] = []
            if isinstance(raw_tips, list):
                for t in raw_tips:
                    s = str(t).strip()
                    if s:
                        tips.append(s)
            result[str(code)] = ChallengeOverride(
                bootstrap_writeups=writeups,
                tips=tips,
            )
        self.challenge_overrides = result

    def get_bootstrap_writeups(self, code: str, flag_count: int = 1) -> list[dict[str, str]]:
        """返回多 flag 题的历史 writeup（单 flag 题返回空列表）。"""
        if flag_count <= 1:
            return []
        override = self.challenge_overrides.get(code)
        if not override:
            return []
        return list(override.bootstrap_writeups)

    def _load_context_limits(self) -> None:
        raw = self._yaml.get("context_limits") or {}
        if not isinstance(raw, dict):
            raw = {}
        windows = raw.get("model_context_windows") or {}
        if not isinstance(windows, dict):
            windows = {}
        # Ensure all values are int
        parsed_windows = {str(k): int(v) for k, v in windows.items() if v}
        if not parsed_windows:
            parsed_windows = {"default": 128_000}
        self.context_limits = ContextLimits(
            model_context_windows=parsed_windows,
            budget_ratio=float(raw.get("budget_ratio", 0.75)),
            max_messages=int(raw.get("max_messages", 24)),
            max_estimated_tokens=int(raw.get("max_estimated_tokens", 40_000)),
            keep_recent_turns=int(raw.get("keep_recent_turns", 8)),
            memory_export_max_chars=int(raw.get("memory_export_max_chars", 2000)),
        )

    def get_available_models(self, count: int = 1) -> list[ModelPoolEntry]:
        """Get up to *count* available models, sorted by priority."""
        result = []
        for m in self.model_pool:
            if m.available:
                result.append(m)
                if len(result) >= count:
                    break
        return result

    def get_model_entry_by_id(self, model_id: str) -> ModelPoolEntry | None:
        """Look up a model pool entry by its id."""
        for m in self.model_pool:
            if m.id == model_id:
                return m
        return None

    def get_model_for_role(self, role: str) -> ModelPoolEntry | None:
        """Get model config for a given role (decision/worker/default).

        Falls back: role-specific → default → first model in pool → None.
        """
        assignment = self.model_assignment
        model_id = ""
        if role == "decision":
            model_id = assignment.decision or assignment.default
        elif role == "worker":
            model_id = assignment.worker or assignment.default
        else:
            model_id = assignment.default

        if model_id:
            entry = self.get_model_entry_by_id(model_id)
            if entry:
                return entry

        # Fallback to first available model in pool
        return self.model_pool[0] if self.model_pool else None


# Instantiate global singleton
SETTINGS = Settings()


# ---------------------------------------------------------------------------
# Runtime defaults
# ---------------------------------------------------------------------------

DEFAULT_MCP_BASE_URL = "http://127.0.0.1:8088/mcp/"
DEFAULT_TOKENHUB_BASE_URL = "https://tokenhub.tencentmaas.com/v1"
DEFAULT_TOKENHUB_MODEL = "ep-jsc7o0kw"
DEFAULT_TOKENHUB_API_KEY = ""
DEFAULT_COMPETITION_RATE_LIMIT_SECONDS = 0.35
DEFAULT_COMPETITION_POLL_INTERVAL_SECONDS = 10.0


def _bootstrap_runtime_env() -> None:
    configured_api_key = (
        os.getenv("TOKENHUB_API_KEY", "").strip()
        or os.getenv("GPUSTACK_API_KEY", "").strip()
        or os.getenv("DEEPSEEK_API_KEY", "").strip()
    )
    configured_mcp_base_url = os.getenv("MCP_BASE_URL", "").strip()
    configured_model = os.getenv("TOKENHUB_MODEL", "").strip()

    if not os.getenv("TOKENHUB_BASE_URL", "").strip():
        os.environ["TOKENHUB_BASE_URL"] = DEFAULT_TOKENHUB_BASE_URL
    if configured_api_key and not os.getenv("TOKENHUB_API_KEY", "").strip():
        os.environ["TOKENHUB_API_KEY"] = configured_api_key
    if not os.getenv("TOKENHUB_MODEL", "").strip():
        os.environ["TOKENHUB_MODEL"] = configured_model or DEFAULT_TOKENHUB_MODEL
    if not os.getenv("MCP_BASE_URL", "").strip():
        os.environ["MCP_BASE_URL"] = configured_mcp_base_url or DEFAULT_MCP_BASE_URL


load_project_env()
_bootstrap_runtime_env()

TOKENHUB_BASE_URL = os.getenv("TOKENHUB_BASE_URL", DEFAULT_TOKENHUB_BASE_URL).strip() or DEFAULT_TOKENHUB_BASE_URL
TOKENHUB_API_KEY = os.getenv("TOKENHUB_API_KEY", DEFAULT_TOKENHUB_API_KEY).strip()
TOKENHUB_MODEL = os.getenv("TOKENHUB_MODEL", DEFAULT_TOKENHUB_MODEL).strip() or DEFAULT_TOKENHUB_MODEL
MCP_BASE_URL = os.getenv("MCP_BASE_URL", DEFAULT_MCP_BASE_URL).strip() or DEFAULT_MCP_BASE_URL

# Model config resolution: config.yml model_assignment > .env TOKENHUB_*
_worker_entry = SETTINGS.get_model_for_role("worker")
_decision_entry = SETTINGS.get_model_for_role("decision")
_decision_fallback_entry = SETTINGS.get_model_for_role("default")

# Worker model (used by all specialist agents)
WORKER_MODEL = _worker_entry.model if _worker_entry else TOKENHUB_MODEL
WORKER_BASE_URL = _worker_entry.base_url if _worker_entry else TOKENHUB_BASE_URL
WORKER_API_KEY = _worker_entry.api_key if _worker_entry else TOKENHUB_API_KEY
WORKER_FORMAT = _worker_entry.api_format if _worker_entry else "openai"

# Decision model (used by supervisor/planner/mapper)
DECISION_MODEL = _decision_entry.model if _decision_entry else TOKENHUB_MODEL
DECISION_BASE_URL = _decision_entry.base_url if _decision_entry else TOKENHUB_BASE_URL
DECISION_API_KEY = _decision_entry.api_key if _decision_entry else TOKENHUB_API_KEY
DECISION_FORMAT = _decision_entry.api_format if _decision_entry else "openai"
DECISION_FALLBACK_MODEL = _decision_fallback_entry.model if _decision_fallback_entry else WORKER_MODEL
DECISION_FALLBACK_BASE_URL = _decision_fallback_entry.base_url if _decision_fallback_entry else WORKER_BASE_URL
DECISION_FALLBACK_API_KEY = _decision_fallback_entry.api_key if _decision_fallback_entry else WORKER_API_KEY
DECISION_FALLBACK_FORMAT = _decision_fallback_entry.api_format if _decision_fallback_entry else WORKER_FORMAT

DEFAULT_MAX_TURNS = _read_int_env("AGENT_MAX_TURNS", SETTINGS.agent_defaults.llm_max_turns)
COMPETITION_SERVER_URL = SETTINGS.competition.server or os.getenv("COMPETITION_SERVER_URL", "").strip()
COMPETITION_AGENT_TOKEN = SETTINGS.competition.token or os.getenv("COMPETITION_AGENT_TOKEN", "").strip()
COMPETITION_RATE_LIMIT_SECONDS = _read_float_env("COMPETITION_RATE_LIMIT_SECONDS", DEFAULT_COMPETITION_RATE_LIMIT_SECONDS)
COMPETITION_POLL_INTERVAL_SECONDS = _read_float_env("COMPETITION_POLL_INTERVAL_SECONDS", DEFAULT_COMPETITION_POLL_INTERVAL_SECONDS)

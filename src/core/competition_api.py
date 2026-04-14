"""Tencent hackathon competition API helpers and scheduling policy."""

from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass
from typing import Any, Iterable

import requests

FLAG_RE = re.compile(r"(?i)\bflag\{[^}\r\n]{1,256}\}")
DIFFICULTY_ORDER = {"hard": 0, "medium": 1, "easy": 2}
PORTFOLIO_ORDER = ("hard", "medium", "easy")


@dataclass(frozen=True, slots=True)
class CompetitionConfig:
    server_url: str
    agent_token: str
    rate_limit_seconds: float = 0.35
    poll_interval_seconds: float = 10.0
    workflow_id: str = ""
    arena_id: str = ""


@dataclass(frozen=True, slots=True)
class CompetitionChallenge:
    code: str
    title: str
    difficulty: str
    description: str
    level: int
    total_score: int
    total_got_score: int
    flag_count: int
    flag_got_count: int
    hint_viewed: bool
    instance_status: str
    entrypoint: tuple[str, ...]

    @property
    def is_solved(self) -> bool:
        return self.flag_count > 0 and self.flag_got_count >= self.flag_count

    @property
    def is_running(self) -> bool:
        return self.instance_status == "running"


class CompetitionAPIError(RuntimeError):
    def __init__(self, message: str, response: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.response = response or {}


class CompetitionClient:
    """Small rate-limited HTTP client for the hackathon challenge API."""

    def __init__(self, config: CompetitionConfig) -> None:
        self.config = config
        self.base_url = f"{config.server_url.rstrip('/')}/api"
        self._session = requests.Session()
        self._session.headers.update({"Agent-Token": config.agent_token})
        self._rate_lock = threading.Lock()
        self._last_call_at = 0.0

    def _throttle(self) -> None:
        with self._rate_lock:
            elapsed = time.time() - self._last_call_at
            if elapsed < self.config.rate_limit_seconds:
                time.sleep(self.config.rate_limit_seconds - elapsed)
            self._last_call_at = time.time()

    def _request(self, method: str, path: str, *, json_body: dict[str, Any] | None = None) -> dict[str, Any]:
        self._throttle()
        response = self._session.request(
            method.upper(),
            f"{self.base_url}{path}",
            json=json_body,
            timeout=30,
        )
        try:
            payload = response.json()
        except Exception:
            payload = {}
        if not response.ok:
            raise CompetitionAPIError(
                str(payload.get("message") or f"HTTP {response.status_code}: {response.reason}"),
                payload if isinstance(payload, dict) else {"http_status": response.status_code},
            )
        if not isinstance(payload, dict):
            raise CompetitionAPIError("invalid competition API response")
        if int(payload.get("code", -1)) != 0:
            raise CompetitionAPIError(str(payload.get("message") or "competition API error"), payload)
        return payload

    def list_challenges(self) -> dict[str, Any]:
        payload = self._request("GET", "/challenges")
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        challenges = [
            CompetitionChallenge(
                code=str(item.get("code", "")).strip(),
                title=str(item.get("title", "")).strip(),
                difficulty=str(item.get("difficulty", "")).strip().lower() or "medium",
                description=str(item.get("description", "")).strip(),
                level=int(item.get("level") or 0),
                total_score=int(item.get("total_score") or 0),
                total_got_score=int(item.get("total_got_score") or 0),
                flag_count=int(item.get("flag_count") or 0),
                flag_got_count=int(item.get("flag_got_count") or 0),
                hint_viewed=bool(item.get("hint_viewed")),
                instance_status=str(item.get("instance_status", "")).strip().lower() or "stopped",
                entrypoint=tuple(str(value).strip() for value in (item.get("entrypoint") or []) if str(value).strip()),
            )
            for item in (data.get("challenges") or [])
            if str(item.get("code", "")).strip()
        ]
        return {
            "current_level": int(data.get("current_level") or 0),
            "total_challenges": int(data.get("total_challenges") or len(challenges)),
            "solved_challenges": int(data.get("solved_challenges") or 0),
            "challenges": challenges,
        }

    def start_challenge(self, code: str) -> dict[str, Any]:
        payload = self._request("POST", "/start_challenge", json_body={"code": code})
        data = payload.get("data")
        if isinstance(data, list):
            return {"entrypoint": [str(value).strip() for value in data if str(value).strip()], "already_completed": False}
        if isinstance(data, dict):
            entrypoint = data.get("entrypoint")
            if isinstance(entrypoint, list):
                normalized_entrypoint = [str(value).strip() for value in entrypoint if str(value).strip()]
            else:
                normalized_entrypoint = []
            return {
                "entrypoint": normalized_entrypoint,
                "already_completed": bool(data.get("already_completed")),
            }
        return {"entrypoint": [], "already_completed": False}

    def stop_challenge(self, code: str) -> None:
        self._request("POST", "/stop_challenge", json_body={"code": code})

    def view_hint(self, code: str) -> str:
        payload = self._request("POST", "/hint", json_body={"code": code})
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        return str(data.get("hint_content", "")).strip()

    def submit_flag(self, code: str, flag: str) -> dict[str, Any]:
        payload = self._request("POST", "/submit", json_body={"code": code, "flag": flag})
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        return dict(data)


def select_challenge_portfolio(
    challenges: Iterable[CompetitionChallenge],
    *,
    active_runs: dict[str, dict[str, Any]] | None = None,
    limit: int = 3,
) -> list[CompetitionChallenge]:
    """Choose up to three unsolved challenges: hard + medium + easy, with hard priority fallback."""
    active_runs = active_runs or {}
    active_codes = set(active_runs)
    active_difficulties = {
        str(payload.get("difficulty", "")).strip().lower()
        for payload in active_runs.values()
        if str(payload.get("difficulty", "")).strip()
    }
    available = [
        challenge
        for challenge in challenges
        if not challenge.is_solved and challenge.code not in active_codes
    ]
    available.sort(
        key=lambda item: (
            DIFFICULTY_ORDER.get(item.difficulty, 99),
            item.level,
            -item.total_score,
            item.title,
        )
    )

    selected: list[CompetitionChallenge] = []
    selected_codes: set[str] = set()
    for difficulty in PORTFOLIO_ORDER:
        if difficulty in active_difficulties:
            continue
        candidate = next(
            (
                item
                for item in available
                if item.difficulty == difficulty and item.code not in selected_codes
            ),
            None,
        )
        if candidate is None:
            continue
        selected.append(candidate)
        selected_codes.add(candidate.code)
        if len(active_codes) + len(selected) >= limit:
            return selected

    for difficulty in PORTFOLIO_ORDER:
        for candidate in available:
            if candidate.code in selected_codes or candidate.difficulty != difficulty:
                continue
            selected.append(candidate)
            selected_codes.add(candidate.code)
            if len(active_codes) + len(selected) >= limit:
                return selected
    return selected


def build_competition_target(
    challenge: CompetitionChallenge,
    *,
    entrypoints: Iterable[str],
    hint: str = "",
) -> str:
    normalized_entrypoints = [str(value).strip() for value in entrypoints if str(value).strip()]
    lines = [
        "【比赛赛题任务】",
        f"- challenge_code: {challenge.code}",
        f"- title: {challenge.title}",
        f"- difficulty: {challenge.difficulty}",
        f"- level: {challenge.level}",
        f"- flag_count: {challenge.flag_count}",
        f"- description: {challenge.description}",
        f"- entrypoints: {', '.join(normalized_entrypoints) if normalized_entrypoints else '(none)'}",
        f"- hint: {hint or '(none)'}",
        "",
        "要求：",
        "1. 立刻从实例入口开始渗透测试，不要等待额外人工指令。",
        "2. 优先寻找并提取真实 flag；如果存在多个 flag，尽量全部找出。",
        "3. 最终输出必须原样包含 flag 值，不允许伪造或猜测。",
    ]
    return "\n".join(lines).strip()


def extract_flag_candidates(payload: Any) -> list[str]:
    """Extract normalized flag-looking strings from task result payloads."""
    candidates: list[str] = []
    if isinstance(payload, dict):
        raw_values = []
        flag_value = str(payload.get("flag", "")).strip()
        if flag_value:
            raw_values.append(flag_value)
        if isinstance(payload.get("flags"), list):
            raw_values.extend(str(value).strip() for value in payload.get("flags") if str(value).strip())
        raw_values.append(str(payload))
    else:
        raw_values = [str(payload or "")]

    seen: set[str] = set()
    for raw in raw_values:
        for match in FLAG_RE.findall(raw):
            normalized = match.strip()
            if normalized.lower() in seen:
                continue
            seen.add(normalized.lower())
            candidates.append(normalized)
    return candidates


def mask_token(token: str) -> str:
    text = str(token or "").strip()
    if len(text) <= 8:
        return "*" * len(text)
    return f"{text[:4]}***{text[-4:]}"

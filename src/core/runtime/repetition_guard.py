"""Duplicate-call and stalled-path detection for tasks and tools."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any


def _normalize_execute_code_arguments(arguments: Any) -> Any:
    if not isinstance(arguments, dict):
        return arguments
    normalized = dict(arguments)
    code = normalized.get("code")
    if isinstance(code, str):
        lines = []
        for line in code.splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            if stripped.startswith("#"):
                continue
            lines.append(re.sub(r"\s+", " ", stripped))
        normalized["code"] = "\n".join(lines)[:4000]
    return normalized


def _stable_json(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    except TypeError:
        return str(value)


def _hash_text(value: str) -> str:
    return hashlib.sha1(value.encode("utf-8")).hexdigest()


class RepetitionGuard:
    def __init__(self, state_dir: str | Path) -> None:
        self.state_dir = Path(state_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.path = self.state_dir / "repetition_guard.json"

    def _load(self) -> dict[str, list[dict[str, Any]]]:
        if not self.path.exists():
            return {}
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return {}
        return payload if isinstance(payload, dict) else {}

    def _save(self, payload: dict[str, list[dict[str, Any]]]) -> None:
        self.path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n",
            encoding="utf-8",
        )

    def _fingerprint(self, *, kind: str, name: str, arguments: Any) -> str:
        if kind == "tool" and name == "mcp__sandbox__execute_code":
            arguments = _normalize_execute_code_arguments(arguments)
        return _hash_text(f"{kind}:{name}:{_stable_json(arguments)}")

    def should_block(self, *, scope: str, kind: str, name: str, arguments: Any) -> bool:
        payload = self._load()
        items = payload.get(scope, [])
        fingerprint = self._fingerprint(kind=kind, name=name, arguments=arguments)
        matching = [item for item in items[-6:] if item.get("fingerprint") == fingerprint]
        if len(matching) < 2:
            return False
        recent = matching[-2:]
        output_hashes = {item.get("output_hash") for item in recent if item.get("output_hash")}
        return len(output_hashes) == 1 and len(recent) == 2

    def register(
        self,
        *,
        scope: str,
        kind: str,
        name: str,
        arguments: Any,
        result: Any,
    ) -> dict[str, Any]:
        payload = self._load()
        items = payload.setdefault(scope, [])
        fingerprint = self._fingerprint(kind=kind, name=name, arguments=arguments)
        output_hash = _hash_text(_stable_json(result))
        items.append(
            {
                "fingerprint": fingerprint,
                "kind": kind,
                "name": name,
                "arguments": arguments,
                "output_hash": output_hash,
            }
        )
        payload[scope] = items[-50:]
        self._save(payload)
        duplicate_count = 0
        for item in reversed(payload[scope]):
            if item.get("fingerprint") == fingerprint and item.get("output_hash") == output_hash:
                duplicate_count += 1
            else:
                break
        return {
            "fingerprint": fingerprint,
            "output_hash": output_hash,
            "duplicate_count": duplicate_count,
            "stalled": duplicate_count >= 2,
        }

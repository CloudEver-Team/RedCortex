"""Result guards and response-delta helpers for the orchestration loop."""

from __future__ import annotations

import json
from difflib import unified_diff
from typing import Any


def is_empty_result(result: Any) -> bool:
    """Return true when a worker result has no usable finding, evidence, flag, or error."""
    if not isinstance(result, dict):
        return not str(result or "").strip()
    if str(result.get("flag", "")).strip():
        return False
    if isinstance(result.get("findings"), list) and any(str(item or "").strip() for item in result.get("findings", [])):
        return False
    if isinstance(result.get("evidence"), list) and any(str(item or "").strip() for item in result.get("evidence", [])):
        return False
    if isinstance(result.get("evidence_ids"), list) and any(str(item or "").strip() for item in result.get("evidence_ids", [])):
        return False
    return not str(result.get("error", "") or "").strip()


def _normalize_payload(value: Any) -> str:
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False, indent=2, default=str)
    except TypeError:
        return str(value)


def summarize_response_diff(baseline: Any, candidate: Any, *, max_lines: int = 40) -> str:
    baseline_text = _normalize_payload(baseline).splitlines()
    candidate_text = _normalize_payload(candidate).splitlines()
    diff_lines = list(
        unified_diff(
            baseline_text,
            candidate_text,
            fromfile="baseline",
            tofile="candidate",
            lineterm="",
        )
    )
    if not diff_lines:
        return "no_diff"
    return "\n".join(diff_lines[: max(1, max_lines)])

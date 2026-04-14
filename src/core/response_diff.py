"""Utilities for summarizing deltas between baseline and exploit responses."""

from __future__ import annotations

import json
from difflib import unified_diff
from typing import Any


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

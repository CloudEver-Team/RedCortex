"""Task-level duplicate-action and stalled-result detection."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any


def _normalize_scalar(value: Any) -> Any:
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return text[:600]


def _normalize_payload(payload: Any) -> Any:
    if isinstance(payload, dict):
        normalized: dict[str, Any] = {}
        for key in sorted(payload):
            if key in {"history", "evidence_ids", "verification"}:
                continue
            normalized[str(key)] = _normalize_payload(payload[key])
        return normalized
    if isinstance(payload, list):
        return [_normalize_payload(item) for item in payload[:8]]
    return _normalize_scalar(payload)


def _hash_dict(data: Any) -> str:
    encoded = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _task_description_preview(description: str) -> str:
    lines = [re.sub(r"\s+", " ", line).strip() for line in str(description or "").splitlines()]
    compact = " | ".join(line for line in lines if line)
    return compact[:280]


def fingerprint_task(task: Any) -> str:
    normalized = {
        "stage": str(getattr(task, "stage", "") or "").strip(),
        "owner": str(getattr(task, "owner", "") or "").strip(),
        "strategy": str(getattr(task, "strategy", "") or "").strip(),
        "branch_id": str(getattr(task, "branch_id", "") or "").strip(),
        "session_key": str(getattr(task, "session_key", "") or "").strip(),
        "description": _task_description_preview(getattr(task, "description", "")),
        "inputs": _normalize_payload(getattr(task, "inputs", {}) or {}),
    }
    return _hash_dict(normalized)


def fingerprint_result(result: Any) -> str:
    if isinstance(result, dict):
        normalized = {
            "flag": _normalize_scalar(result.get("flag", "")),
            "findings": [_normalize_scalar(item) for item in (result.get("findings") or [])[:4]],
            "evidence": [_normalize_scalar(item) for item in (result.get("evidence") or [])[:4]],
            "error": _normalize_scalar(result.get("error", "")),
            "verification_status": _normalize_scalar((result.get("verification") or {}).get("status", "")),
            "verified_findings": [
                _normalize_scalar(item)
                for item in ((result.get("verification") or {}).get("verified_findings") or [])[:3]
            ],
        }
    else:
        normalized = _normalize_scalar(result)
    return _hash_dict({"result": normalized})


def summarize_result(result: Any) -> str:
    if isinstance(result, dict):
        if str(result.get("flag", "")).strip():
            return f"flag={str(result.get('flag')).strip()[:80]}"
        findings = result.get("findings") if isinstance(result.get("findings"), list) else []
        if findings:
            return _normalize_scalar(findings[0])
        error = str(result.get("error", "")).strip()
        if error:
            return error[:120]
    return _normalize_scalar(result)


def is_empty_result(result: Any) -> bool:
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


def classify_failure(result: Any) -> str:
    """Classify a task result into a failure level.

    Returns one of:
    - "ok"               — task succeeded (has flag or non-empty findings)
    - "L0_empty"         — empty result, no findings
    - "L1_tool_error"    — tool crash, timeout, or traceback
    - "L2_prerequisite"  — auth/permission/404 blocked further progress
    - "L3_wrong_hypothesis" — non-empty result but all findings rejected/suspicious
    """
    if not isinstance(result, dict):
        return "L0_empty" if not str(result or "").strip() else "ok"

    if str(result.get("flag") or "").strip():
        return "ok"

    error_text = str(result.get("error") or "").strip().lower()
    result_summary = str(result.get("result_summary") or "").strip().lower()
    all_text = f"{error_text} {result_summary}"

    # Also scan findings for error patterns
    findings = result.get("findings") if isinstance(result.get("findings"), list) else []
    findings_text = " ".join(str(f or "").strip().lower() for f in findings[:6])
    all_text = f"{all_text} {findings_text}"

    # L1: tool-level errors
    l1_patterns = ("traceback", "exception", "timed out", "timeout", "connection refused",
                   "connection reset", "errno", "oserror", "runtimeerror", "modulenotfounderror")
    if error_text and any(pat in all_text for pat in l1_patterns):
        return "L1_tool_error"
    if error_text and ("error" in error_text or "failed" in error_text):
        return "L1_tool_error"

    # L2: prerequisite / access issues
    l2_patterns = ("permission denied", "403 forbidden", "401 unauthorized", "auth required",
                   "access denied", "not found", "404", "login required", "authentication",
                   "waf", "blocked", "rate limit", "too many requests")
    if any(pat in all_text for pat in l2_patterns):
        return "L2_prerequisite"

    # L3: hypothesis wrong — judge marked suspicious/rejected
    verification = result.get("verification") if isinstance(result.get("verification"), dict) else {}
    v_status = str(verification.get("status") or "").strip().lower()
    if v_status in ("suspicious", "rejected") and findings:
        return "L3_wrong_hypothesis"

    # L0: empty
    if is_empty_result(result):
        return "L0_empty"

    # Has findings and no error → ok
    if any(str(f or "").strip() for f in findings):
        return "ok"

    return "L0_empty"





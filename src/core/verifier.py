"""Lightweight fallback verification heuristics used before judge-agent review."""

from __future__ import annotations

from typing import Any


def verify_result(result: dict[str, Any] | None, *, evidence_ids: list[str] | None = None) -> dict[str, Any]:
    payload = dict(result or {})
    evidence_refs = [str(item).strip() for item in (evidence_ids or []) if str(item or "").strip()]
    findings = [
        str(item).strip()
        for item in (payload.get("findings") or [])
        if str(item or "").strip()
    ] if isinstance(payload.get("findings"), list) else []
    evidence = [
        str(item).strip()
        for item in (payload.get("evidence") or [])
        if str(item or "").strip()
    ] if isinstance(payload.get("evidence"), list) else []
    flag = str(payload.get("flag") or "").strip()
    error = str(payload.get("error") or "").strip()

    if flag:
        return {
            "confirmed": True,
            "confidence": 1.0,
            "status": "confirmed",
            "flag": flag,
            "judgement": "result contains a flag and evidence chain can be attached",
            "verified_findings": findings[:5],
            "missing_evidence": [],
        }

    if error:
        return {
            "confirmed": False,
            "confidence": 0.2,
            "status": "rejected",
            "flag": "",
            "judgement": error[:240],
            "verified_findings": [],
            "missing_evidence": ["successful exploitation evidence"],
        }

    evidence_count = len(evidence_refs) + len(evidence)
    if findings and evidence_count:
        return {
            "confirmed": True,
            "confidence": 0.8,
            "status": "confirmed",
            "flag": "",
            "judgement": "findings are backed by recorded evidence",
            "verified_findings": findings[:5],
            "missing_evidence": [],
        }

    if findings:
        return {
            "confirmed": False,
            "confidence": 0.55,
            "status": "suspicious",
            "flag": "",
            "judgement": "findings exist but evidence chain is still weak",
            "verified_findings": [],
            "missing_evidence": ["durable replayable evidence"],
        }

    return {
        "confirmed": False,
        "confidence": 0.3,
        "status": "unverified",
        "flag": "",
        "judgement": "no finding or flag was confirmed",
        "verified_findings": [],
        "missing_evidence": ["meaningful evidence or validated findings"],
    }

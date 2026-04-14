"""Heuristics for extracting scene-aware structured context from markdown state."""

from __future__ import annotations

import re
from collections import defaultdict
from typing import Any


URL_PATTERN = re.compile(r"https?://[^\s)\]>\"']+")
API_PATTERN = re.compile(r"(?<![A-Za-z0-9_])/(?:[A-Za-z0-9._-]+/?){1,6}")
TOKEN_PATTERN = re.compile(r"(csrf|token|session|cookie|jwt|bearer|auth)", re.IGNORECASE)


def _unique(values: list[str]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for item in values:
        text = str(item or "").strip()
        if text and text not in seen:
            seen.add(text)
            result.append(text)
    return result


def _infer_candidate_vulns(text: str) -> list[str]:
    lowered = text.lower()
    candidates: list[str] = []
    if any(keyword in lowered for keyword in ("search", "query", "redirect", "comment", "message")):
        candidates.append("xss")
    if any(keyword in lowered for keyword in ("user", "order", "profile", "account", "id=")):
        candidates.append("idor")
    if any(keyword in lowered for keyword in ("template", "{{", "render", "jinja", "twig")):
        candidates.append("ssti")
    if any(keyword in lowered for keyword in ("upload", "file", "avatar", "image")):
        candidates.append("upload")
    return _unique(candidates)


def build_scene_catalog(analysis_context: str) -> list[dict[str, Any]]:
    text = str(analysis_context or "")
    urls = _unique(URL_PATTERN.findall(text))
    apis = _unique(
        [
            route
            for route in API_PATTERN.findall(text)
            if len(route) > 1 and route not in {"/", "/api"}
        ]
    )
    auth_refs = _unique(
        [
            matched.group(0)
            for matched in TOKEN_PATTERN.finditer(text)
        ]
    )
    grouped_routes: dict[str, list[str]] = defaultdict(list)
    for route in apis:
        head = route.strip("/").split("/", 1)[0] if route.strip("/") else "root"
        grouped_routes[head or "root"].append(route)

    scenes: list[dict[str, Any]] = []
    if urls or apis:
        scene_index = 0
        for group_name, routes in grouped_routes.items() or {"surface": apis}.items():
            scene_index += 1
            joined_text = "\n".join(routes)
            scenes.append(
                {
                    "scene_id": f"scene-{scene_index:02d}-{group_name or 'surface'}",
                    "title": group_name or "surface",
                    "pages": urls[:6],
                    "apis": _unique(routes),
                    "auth": list(auth_refs[:6]),
                    "control_edges": [[routes[index], routes[index + 1]] for index in range(max(0, len(routes) - 1))][:6],
                    "data_edges": [],
                    "candidate_vulns": _infer_candidate_vulns(joined_text or text),
                }
            )

    if not scenes:
        scenes.append(
            {
                "scene_id": "scene-01-bootstrap",
                "title": "bootstrap",
                "pages": urls[:3],
                "apis": apis[:8],
                "auth": auth_refs[:4],
                "control_edges": [],
                "data_edges": [],
                "candidate_vulns": _infer_candidate_vulns(text),
            }
        )
    return scenes


def summarize_scene_catalog(scenes: list[dict[str, Any]], *, limit: int = 4) -> str:
    lines = ["[Scene Catalog]"]
    for scene in scenes[: max(1, limit)]:
        lines.append(f"- scene_id: {scene.get('scene_id', '')}")
        title = str(scene.get("title", "")).strip()
        if title:
            lines.append(f"  title: {title}")
        apis = ", ".join(str(item) for item in (scene.get("apis") or [])[:6])
        if apis:
            lines.append(f"  apis: {apis}")
        auth = ", ".join(str(item) for item in (scene.get("auth") or [])[:4])
        if auth:
            lines.append(f"  auth: {auth}")
        vulns = ", ".join(str(item) for item in (scene.get("candidate_vulns") or [])[:4])
        if vulns:
            lines.append(f"  candidate_vulns: {vulns}")
    return "\n".join(lines)

"""Shared path resolution helpers for external provider bridges."""

from __future__ import annotations

import os
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[3]


def resolve_provider_root(*, env_var: str, relative_path: str, provider_label: str) -> Path:
    candidates: list[Path] = []

    configured = str(os.getenv(env_var, "")).strip()
    if configured:
        candidates.append(Path(configured).expanduser())

    candidates.append(PROJECT_ROOT / relative_path)

    seen: set[str] = set()
    unique_candidates: list[Path] = []
    for candidate in candidates:
        normalized = str(candidate.resolve(strict=False))
        if normalized in seen:
            continue
        seen.add(normalized)
        unique_candidates.append(candidate)

    for candidate in unique_candidates:
        if candidate.exists():
            return candidate

    searched = ", ".join(str(path) for path in unique_candidates)
    raise FileNotFoundError(
        f"{provider_label} root not found. Set `{env_var}` or ensure one of these paths exists: {searched}"
    )


def ensure_import_path(path: Path) -> None:
    candidate = str(path)
    if candidate not in sys.path:
        sys.path.insert(0, candidate)


def ensure_project_namespace_path() -> None:
    """Expose the project directory as importable ``tecent_penetration.*`` namespace.

    Several bundled upstream projects import modules via absolute package paths such as
    ``tecent_penetration.其他项目.ctfSolver...``. Those imports only resolve when the
    parent of ``PROJECT_ROOT`` is present on ``sys.path``.
    """
    ensure_import_path(PROJECT_ROOT.parent)

"""Trusted file access helpers for Web API file preview endpoints."""

from __future__ import annotations

from pathlib import Path


def is_path_within_roots(path: str | Path, roots: tuple[Path, ...]) -> bool:
    """Return whether ``path`` resolves inside one of the trusted roots."""
    file_path = Path(path).resolve()
    return any(trusted_root == file_path or trusted_root in file_path.parents for trusted_root in roots)


def read_trusted_text_file(path: str | Path, roots: tuple[Path, ...]) -> tuple[Path, str]:
    """Resolve and read a text file after checking it is under a trusted root."""
    file_path = Path(path).resolve()
    if not is_path_within_roots(file_path, roots):
        raise PermissionError("path is outside trusted roots")
    if not file_path.exists() or not file_path.is_file():
        raise FileNotFoundError(str(file_path))
    return file_path, file_path.read_text(encoding="utf-8")

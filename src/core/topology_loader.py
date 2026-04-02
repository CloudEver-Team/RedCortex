"""Helpers for reading topology and node files."""

from __future__ import annotations

from pathlib import Path


def read_text_file(filepath: str | Path) -> str:
    path = Path(filepath)
    return path.read_text(encoding="utf-8")

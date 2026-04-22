"""Minimal memory store for topology.md and nodes/*.md.

Flag deduplication is done by parsing flag patterns from node markdown files.
"""

from __future__ import annotations

import re
from pathlib import Path


def _ensure_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    return path


_FLAG_RE = re.compile(r"flag\{[^}]+\}")


class MemoryStore:
    def __init__(self, state_dir: str | Path, *, topology_file: str | Path | None = None) -> None:
        self.state_dir = _ensure_dir(Path(state_dir))
        self.topology_file: Path | None = Path(topology_file) if topology_file else None

    # ── topology reading ─────────────────────────────────────────

    def _read_topology_tail(self, max_chars: int = 6000) -> str:
        if not self.topology_file or not self.topology_file.exists():
            return ""
        text = self.topology_file.read_text(encoding="utf-8", errors="replace")
        if len(text) <= max_chars:
            return text
        return "... (truncated) ...\n" + text[-max_chars:]

    def _list_node_summaries(self, max_nodes: int = 10) -> list[str]:
        if not self.topology_file:
            return []
        nodes_dir = self.topology_file.parent / "nodes"
        if not nodes_dir.is_dir():
            return []
        summaries: list[str] = []
        for md in sorted(nodes_dir.glob("*.md"))[:max_nodes]:
            first_lines = md.read_text(encoding="utf-8", errors="replace").strip().splitlines()[:3]
            summaries.append(f"[{md.stem}] {' | '.join(first_lines)}")
        return summaries

    # ── flags (parsed from node files) ───────────────────────────

    def load_flags_from_nodes(self) -> list[str]:
        """Scan all nodes/*.md for flag{...} patterns and return deduplicated list."""
        if not self.topology_file:
            return []
        nodes_dir = self.topology_file.parent / "nodes"
        if not nodes_dir.is_dir():
            return []
        seen: set[str] = set()
        flags: list[str] = []
        for md in sorted(nodes_dir.glob("*.md")):
            text = md.read_text(encoding="utf-8", errors="replace")
            for match in _FLAG_RE.findall(text):
                if match not in seen:
                    seen.add(match)
                    flags.append(match)
        return flags

    def load_flags(self) -> list[str]:
        """Return deduplicated flags parsed from node markdown files."""
        return self.load_flags_from_nodes()

    # ── prompt context ───────────────────────────────────────────

    def build_prompt_context(self) -> str:
        lines: list[str] = []
        topo = self._read_topology_tail(max_chars=6000)
        if topo:
            lines.append("[Network Topology]")
            lines.append(topo)
        nodes = self._list_node_summaries(max_nodes=8)
        if nodes:
            lines.append("[Node Summaries]")
            lines.extend(nodes)
        flags = self.load_flags_from_nodes()
        if flags:
            lines.append("[Verified Flags]")
            for flag in flags:
                lines.append(f"- {flag}")
        return "\n".join(lines).strip()


def load_flags_from_nodes(nodes_dir: str | Path) -> list[str]:
    """Standalone helper: scan nodes/*.md for flag{...} patterns."""
    nodes_dir = Path(nodes_dir)
    if not nodes_dir.is_dir():
        return []
    seen: set[str] = set()
    flags: list[str] = []
    for md in sorted(nodes_dir.glob("*.md")):
        text = md.read_text(encoding="utf-8", errors="replace")
        for match in _FLAG_RE.findall(text):
            if match not in seen:
                seen.add(match)
                flags.append(match)
    return flags

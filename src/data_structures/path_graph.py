"""Single-node path graph for facts, checks, and findings."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, List, Optional


def _now() -> str:
    return datetime.now().isoformat()


def _slugify(value: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9\u4e00-\u9fff]+", "-", value.strip().lower())
    return cleaned.strip("-") or "node"


@dataclass
class PathNode:
    node_id: str
    node_type: str
    description: str
    created_at: Optional[str] = None
    status: str = "active"
    priority: float = 0.5

    def __post_init__(self) -> None:
        self.created_at = self.created_at or _now()

    def to_dict(self) -> Dict[str, object]:
        return {
            "node_id": self.node_id,
            "node_type": self.node_type,
            "description": self.description,
            "created_at": self.created_at,
            "status": self.status,
            "priority": self.priority,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any], *, node_id: Optional[str] = None) -> "PathNode":
        payload = dict(data)
        payload["node_id"] = node_id or payload.get("node_id")
        return cls(**payload)


@dataclass
class PathEdge:
    source_node_id: str
    target_node_id: str
    relationship: str
    description: str = ""

    def to_dict(self) -> Dict[str, str]:
        return {
            "source": self.source_node_id,
            "target": self.target_node_id,
            "relationship": self.relationship,
            "description": self.description,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "PathEdge":
        return cls(
            source_node_id=data["source"],
            target_node_id=data["target"],
            relationship=data.get("relationship", "related"),
            description=data.get("description", ""),
        )


class PathGraph:
    """Per-node graph of facts, checks, and findings."""

    def __init__(self, host_id: str) -> None:
        self.host_id = host_id
        self.nodes: Dict[str, PathNode] = {}
        self.edges: Dict[str, PathEdge] = {}
        self.updated_at = _now()

    def _touch(self) -> None:
        self.updated_at = _now()

    def _edge_key(self, source_node_id: str, target_node_id: str) -> str:
        return f"{source_node_id}->{target_node_id}"

    def ensure_node(
        self,
        node_type: str,
        description: str,
        *,
        status: str = "active",
        priority: float = 0.5,
    ) -> str:
        base_id = f"{node_type}-{_slugify(description)}"
        node_id = base_id
        counter = 2
        while node_id in self.nodes and self.nodes[node_id].description != description:
            node_id = f"{base_id}-{counter}"
            counter += 1

        existing = self.nodes.get(node_id)
        if existing:
            existing.status = status
            existing.priority = max(existing.priority, priority)
            self._touch()
            return node_id

        self.nodes[node_id] = PathNode(
            node_id=node_id,
            node_type=node_type,
            description=description,
            status=status,
            priority=priority,
        )
        self._touch()
        return node_id

    def add_or_update_edge(
        self,
        source_node_id: str,
        target_node_id: str,
        *,
        relationship: str,
        description: str = "",
    ) -> None:
        if source_node_id not in self.nodes or target_node_id not in self.nodes:
            return

        self.edges[self._edge_key(source_node_id, target_node_id)] = PathEdge(
            source_node_id=source_node_id,
            target_node_id=target_node_id,
            relationship=relationship,
            description=description,
        )
        self._touch()

    def get_nodes_by_type(self, node_type: str) -> List[PathNode]:
        return [node for node in self.nodes.values() if node.node_type == node_type]

    def get_planned_checks(self) -> List[PathNode]:
        return [
            node
            for node in self.get_nodes_by_type("check")
            if node.status in {"active", "planned", "queued"}
        ]

    def get_findings(self) -> List[PathNode]:
        return self.get_nodes_by_type("finding")

    def to_dict(self) -> Dict[str, object]:
        return {
            "host_id": self.host_id,
            "nodes": {node_id: node.to_dict() for node_id, node in self.nodes.items()},
            "edges": [edge.to_dict() for edge in self.edges.values()],
            "updated_at": self.updated_at,
        }

    def save_to_file(self, filepath: str) -> None:
        lines = [
            f"# Path Graph: {self.host_id}",
            "",
            f"- updated_at: {self.updated_at}",
            "",
            "## Facts",
        ]

        def append_nodes(node_type: str) -> None:
            nodes = self.get_nodes_by_type(node_type)
            if not nodes:
                lines.append("- (empty)")
            for node in nodes:
                lines.append(
                    "- node_id: "
                    f"{node.node_id} | status: {node.status} | priority: {node.priority:.2f} | description: {node.description}"
                )
            lines.append("")

        append_nodes("fact")
        lines.append("## Checks")
        append_nodes("check")
        lines.append("## Findings")
        append_nodes("finding")
        lines.append("## Links")
        if not self.edges:
            lines.append("- (empty)")
        for edge in self.edges.values():
            lines.append(
                "- source: "
                f"{edge.source_node_id} | target: {edge.target_node_id} | relationship: {edge.relationship} | description: {edge.description}"
            )
        lines.append("")

        with open(filepath, "w", encoding="utf-8") as handle:
            handle.write("\n".join(lines))

    def load_from_file(self, filepath: str) -> None:
        with open(filepath, "r", encoding="utf-8") as handle:
            text = handle.read()

        self.nodes.clear()
        self.edges.clear()
        host_match = re.search(r"^#\s+Path Graph:\s+(.+?)\s*$", text, re.MULTILINE)
        if host_match:
            self.host_id = host_match.group(1).strip()

        updated_match = re.search(r"^\s*-\s*updated_at:\s*(.+?)\s*$", text, re.MULTILINE)
        self.updated_at = updated_match.group(1).strip() if updated_match else _now()

        node_pattern = re.compile(
            r"^\s*-\s*node_id:\s*(.+?)\s+\|\s+status:\s*(.+?)\s+\|\s+priority:\s*(.+?)\s+\|\s+description:\s*(.+?)\s*$",
            re.MULTILINE,
        )
        current_type = ""
        for line in text.splitlines():
            stripped = line.strip()
            if stripped == "## Facts":
                current_type = "fact"
                continue
            if stripped == "## Checks":
                current_type = "check"
                continue
            if stripped == "## Findings":
                current_type = "finding"
                continue
            if stripped.startswith("## "):
                current_type = ""
                continue
            match = node_pattern.match(line)
            if match and current_type:
                node_id, status, priority, description = match.groups()
                try:
                    priority_value = float(priority)
                except ValueError:
                    priority_value = 0.5
                self.nodes[node_id.strip()] = PathNode(
                    node_id=node_id.strip(),
                    node_type=current_type,
                    description=description.strip(),
                    status=status.strip(),
                    priority=priority_value,
                )

        edge_pattern = re.compile(
            r"^\s*-\s*source:\s*(.+?)\s+\|\s+target:\s*(.+?)\s+\|\s+relationship:\s*(.+?)\s+\|\s+description:\s*(.*?)\s*$",
            re.MULTILINE,
        )
        for source, target, relationship, description in edge_pattern.findall(text):
            source_id = source.strip()
            target_id = target.strip()
            if source_id in self.nodes and target_id in self.nodes:
                self.edges[self._edge_key(source_id, target_id)] = PathEdge(
                    source_node_id=source_id,
                    target_node_id=target_id,
                    relationship=relationship.strip(),
                    description=description.strip(),
                )

    def __repr__(self) -> str:
        return f"PathGraph(host_id={self.host_id}, nodes={len(self.nodes)}, edges={len(self.edges)})"

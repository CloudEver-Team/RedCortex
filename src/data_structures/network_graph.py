"""Global network topology graph."""

from __future__ import annotations

import json
import logging
from collections import deque
from dataclasses import asdict, dataclass, field
from typing import Any, Deque, Dict, List, Optional, Set

logger = logging.getLogger(__name__)


@dataclass
class HostNode:
    """Target node in the global network topology graph."""

    node_id: str
    ip_address: str
    hostname: Optional[str] = None
    operating_system: Optional[str] = None
    open_services: List[str] = field(default_factory=list)
    description: str = ""
    role: Optional[str] = None
    status: str = "unknown"
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, object]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any], *, node_id: Optional[str] = None) -> "HostNode":
        payload = dict(data)
        payload["node_id"] = node_id or payload.get("node_id") or payload.get("id")
        payload.setdefault("metadata", {})
        payload.setdefault("status", "unknown")
        payload.setdefault("open_services", [])
        payload.setdefault("ip_address", payload.get("hostname") or payload["node_id"])
        return cls(**payload)


@dataclass
class NetworkEdge:
    """Relationship between two target nodes."""

    source_node_id: str
    target_node_id: str
    description: str = ""

    def to_dict(self) -> Dict[str, str]:
        return {
            "source": self.source_node_id,
            "target": self.target_node_id,
            "description": self.description,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "NetworkEdge":
        return cls(
            source_node_id=data.get("source") or data.get("from"),
            target_node_id=data.get("target") or data.get("to"),
            description=data.get("description", ""),
        )


class NetworkGraph:
    """Global graph where nodes are targets and edges are relationships."""

    def __init__(self, analysis: str = "") -> None:
        self.analysis = analysis
        self.nodes: Dict[str, HostNode] = {}
        self.edges: Dict[str, NetworkEdge] = {}
        self.adjacency_list: Dict[str, Set[str]] = {}

    def _edge_key(self, source_node_id: str, target_node_id: str) -> str:
        return f"{source_node_id}->{target_node_id}"

    def add_node(self, node: HostNode) -> None:
        self.nodes[node.node_id] = node
        self.adjacency_list.setdefault(node.node_id, set())

    def add_or_update_edge(
        self,
        source_node_id: str,
        target_node_id: str,
        *,
        description: str = "",
    ) -> None:
        if source_node_id not in self.nodes or target_node_id not in self.nodes:
            logger.warning("Invalid edge %s -> %s", source_node_id, target_node_id)
            return

        self.edges[self._edge_key(source_node_id, target_node_id)] = NetworkEdge(
            source_node_id=source_node_id,
            target_node_id=target_node_id,
            description=description,
        )
        self.adjacency_list.setdefault(source_node_id, set()).add(target_node_id)

    def add_edge(self, edge: NetworkEdge) -> None:
        self.add_or_update_edge(
            edge.source_node_id,
            edge.target_node_id,
            description=edge.description,
        )

    def update_node_description(self, node_id: str, description: str) -> None:
        node = self.nodes.get(node_id)
        if node is None:
            logger.warning("Invalid node update for %s", node_id)
            return
        node.description = description

    def get_node(self, node_id: str) -> Optional[HostNode]:
        return self.nodes.get(node_id)

    def get_all_nodes(self) -> List[HostNode]:
        return list(self.nodes.values())

    def get_reachable_nodes(self, start_node_id: str) -> Set[str]:
        if start_node_id not in self.nodes:
            return set()

        visited: Set[str] = set()
        queue: Deque[str] = deque([start_node_id])
        while queue:
            current = queue.popleft()
            if current in visited:
                continue
            visited.add(current)
            for neighbor in self.adjacency_list.get(current, set()):
                if neighbor not in visited:
                    queue.append(neighbor)
        return visited

    def to_dict(self) -> Dict[str, object]:
        return {
            "analysis": self.analysis,
            "nodes": {node_id: node.to_dict() for node_id, node in self.nodes.items()},
            "edges": [edge.to_dict() for edge in self.edges.values()],
        }

    def save_to_file(self, filepath: str) -> None:
        with open(filepath, "w", encoding="utf-8") as handle:
            json.dump(self.to_dict(), handle, indent=2, ensure_ascii=False)

    def load_from_file(self, filepath: str) -> None:
        with open(filepath, "r", encoding="utf-8") as handle:
            data = json.load(handle)

        self.analysis = str(data.get("analysis", "")).strip()
        self.nodes.clear()
        self.edges.clear()
        self.adjacency_list.clear()

        raw_nodes = data.get("nodes", {})
        if isinstance(raw_nodes, dict):
            for node_id, node_data in raw_nodes.items():
                self.add_node(HostNode.from_dict(node_data, node_id=node_id))
        else:
            for node_data in raw_nodes:
                node = HostNode.from_dict(node_data)
                self.add_node(node)

        for edge_data in data.get("edges", []):
            self.add_edge(NetworkEdge.from_dict(edge_data))

    def __repr__(self) -> str:
        return f"NetworkGraph(nodes={len(self.nodes)}, edges={len(self.edges)})"

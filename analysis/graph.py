"""Reverse dependency graph and bounded breadth-first traversal."""
from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass

from .models import Edge


@dataclass(frozen=True)
class Reachable:
    node: str
    path: tuple[Edge, ...]


@dataclass(frozen=True)
class Traversal:
    reachable: tuple[Reachable, ...]
    truncated: bool


class DependencyGraph:
    def __init__(self, edges: tuple[Edge, ...]):
        reverse: dict[str, list[Edge]] = defaultdict(list)
        for edge in edges:
            reverse[edge.target].append(edge)
        self._reverse = {k: tuple(sorted(v, key=lambda e: (e.source, e.kind, e.location.path, e.location.line))) for k, v in reverse.items()}

    def reverse_reachable(self, start: str, *, max_depth: int = 5, max_nodes: int = 200) -> Traversal:
        if max_depth < 0 or max_nodes < 1:
            raise ValueError("max_depth >= 0 and max_nodes >= 1 required")
        queue = deque([(start, 0)])
        parent: dict[str, Edge | None] = {start: None}
        result: list[Reachable] = []
        truncated = False
        while queue:
            node, depth = queue.popleft()
            for edge in self._reverse.get(node, ()):
                if edge.source in parent:
                    continue
                if depth >= max_depth or len(parent) - 1 >= max_nodes:
                    truncated = True
                    continue
                parent[edge.source] = edge
                queue.append((edge.source, depth + 1))
        # Build evidence paths after traversal; each path goes dependent -> root.
        for node in parent:
            if node == start:
                continue
            cursor, path = node, []
            while parent[cursor] is not None:
                edge = parent[cursor]
                assert edge is not None
                path.append(edge)
                cursor = edge.target
            result.append(Reachable(node, tuple(path)))
        return Traversal(tuple(result), truncated)

"""Estimate affected dependents using version-specific reverse paths."""
from __future__ import annotations

from .graph import DependencyGraph
from .models import Change, Finding, Resolution, Status


def impact_findings(changes: tuple[Change, ...], base: Resolution, head: Resolution, *,
                    max_depth: int = 5, max_nodes: int = 200) -> tuple[Finding, ...]:
    graphs = {"base": DependencyGraph(base.edges), "head": DependencyGraph(head.edges)}
    results = []
    for change in changes:
        # Inspect old dependents for removals and current dependents for changes/additions.
        revision = "base" if change.kind == "REMOVED" else "head"
        traversal = graphs[revision].reverse_reachable(change.symbol, max_depth=max_depth, max_nodes=max_nodes)
        for dependent in traversal.reachable:
            evidence = tuple(edge.location for edge in dependent.path)
            results.append(Finding(
                "PY_REVERSE_DEPENDENCY", Status.POTENTIAL_IMPACT, "INFO", dependent.node,
                f"{dependent.node} reaches {change.symbol} in the {revision} graph; may be affected, not a predicted failure.",
                evidence if revision == "base" else (), evidence if revision == "head" else (), dependent.path,
            ))
        if traversal.truncated:
            results.append(Finding(
                "PY_TRAVERSAL_LIMIT", Status.UNRESOLVED, "INFO", change.symbol,
                f"{revision} dependency traversal reached its configured depth/node limit; results are incomplete.",
            ))
    return tuple(results)

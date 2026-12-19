"""Build reproducible JSON-ready reports; no LLM or external service."""
from __future__ import annotations

from collections import Counter
from dataclasses import asdict

from .diff import compare_symbols
from .impact import impact_findings
from .models import Finding, Snapshot, Status
from .resolver import resolve
from .rules import removed_import_findings, signature_findings


def analyze(base: Snapshot, head: Snapshot, *, max_depth: int = 5, max_nodes: int = 200) -> dict:
    if max_depth < 0 or max_nodes < 1:
        raise ValueError("max_depth >= 0 and max_nodes >= 1 required")
    before, after = resolve(base), resolve(head)
    changes = compare_symbols(base, head)
    findings = [
        *signature_findings(changes, after),
        *removed_import_findings(base, head, before),
        *impact_findings(changes, before, after, max_depth=max_depth, max_nodes=max_nodes),
    ]
    for revision, resolution in (("base", before), ("head", after)):
        for diagnostic in resolution.diagnostics:
            locations = (diagnostic.location,)
            findings.append(Finding(
                "PY_UNRESOLVED", Status.UNRESOLVED, "INFO", diagnostic.subject,
                diagnostic.reason, locations if revision == "base" else (), locations if revision == "head" else (),
            ))
    return {
        "schema_version": "1.0",
        "engine": "GitOracle M1",
        "base": {"content_sha256": base.digest, "modules": len(base.modules), "edges": len(before.edges)},
        "head": {"content_sha256": head.digest, "modules": len(head.modules), "edges": len(after.edges)},
        "analysis_limits": {"max_depth": max_depth, "max_nodes_per_change": max_nodes, "llm_calls": 0, "github_calls": 0},
        "limitations": [
            "Static proof within the supported binding model, not runtime execution.",
            "Only unique top-level Python functions and explicit direct imports/calls; dynamic behavior and external dependencies are incomplete.",
            "Direct imported-module attribute mutations are treated as uncertain; indirect monkey patching, import-time execution and arbitrary runtime changes are not modeled.",
            "Local source content digests are not Git commit SHAs.",
        ],
        "diagnostics_by_snapshot": {
            revision: dict(sorted(Counter(d.reason for d in resolution.diagnostics).items()))
            for revision, resolution in (("base", before), ("head", after))
        },
        "changes": [asdict(change) for change in changes],
        "findings": [asdict(finding) for finding in findings],
        "summary": {
            "changed_symbols": len(changes),
            **{status.value: sum(f.status == status for f in findings) for status in Status},
        },
    }

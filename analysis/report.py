"""Build reproducible JSON-ready reports; no LLM or external service."""
from __future__ import annotations

from collections import Counter
from dataclasses import asdict

from .diff import compare_symbols
from .impact import impact_findings
from .models import Finding, Snapshot, Status
from .resolver import resolve
from .test_impact import recommend_tests
from .rules import removed_call_findings, removed_import_findings, signature_findings


def analyze(base: Snapshot, head: Snapshot, *, max_depth: int = 5, max_nodes: int = 200) -> dict:
    if max_depth < 0 or max_nodes < 1:
        raise ValueError("max_depth >= 0 and max_nodes >= 1 required")
    before, after = resolve(base), resolve(head)
    changes = compare_symbols(base, head)
    test_impact = recommend_tests(changes, before, after, head, max_depth=max_depth, max_nodes=max_nodes)
    findings = [
        *signature_findings(changes, before, after),
        *removed_call_findings(changes, before, after, head),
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
        "schema_version": "1.1",
        "engine": "GitOracle M2",
        "base": {"content_sha256": base.digest, "modules": len(base.modules), "edges": len(before.edges)},
        "head": {"content_sha256": head.digest, "modules": len(head.modules), "edges": len(after.edges)},
        "analysis_limits": {"max_depth": max_depth, "max_nodes_per_change": max_nodes, "llm_calls": 0, "github_calls": 0},
        "limitations": [
            "Static proof within the supported binding model, not runtime execution.",
            "Supports unique top-level functions, simple classes/methods, explicit package imports and directly constructed local receivers; external types, complex dispatch and dynamic behavior are incomplete.",
            "Direct imported-module attribute mutations are treated as uncertain; indirect monkey patching, import-time execution and arbitrary runtime changes are not modeled.",
            "Test discovery and dependency paths suggest candidates, not coverage or predicted failures; framework fixtures, dynamic dispatch and import hooks are incomplete.",
            "Local source content digests are not Git commit SHAs.",
        ],
        "diagnostics_by_snapshot": {
            revision: dict(sorted(Counter(d.reason for d in resolution.diagnostics).items()))
            for revision, resolution in (("base", before), ("head", after))
        },
        "resolution": {
            revision: {"indexed_call_sites": sum(len(m.calls) for m in snapshot.modules),
                       "resolved_callable_sites": len(result.calls),
                       "certain_callable_sites": sum(c.certain for c in result.calls)}
            for revision, snapshot, result in (("base", base, before), ("head", head, after))
        },
        "test_impact": test_impact,
        "changes": [asdict(change) for change in changes],
        "findings": [asdict(finding) for finding in findings],
        "summary": {
            "changed_symbols": len(changes),
            **{status.value: sum(f.status == status for f in findings) for status in Status},
        },
    }

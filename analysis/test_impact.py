"""Conservative candidate test selection from versioned graph evidence."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import asdict
from pathlib import PurePosixPath

from .graph import DependencyGraph
from .models import Change, Resolution, Snapshot
from .resolver import unique_modules, unique_symbols


def is_test_file(path: str) -> bool:
    p = PurePosixPath(path)
    return p.name.startswith("test_") or p.name.endswith("_test.py") or p.name == "test.py" or "tests" in p.parts[:-1]


def recommend_tests(changes: tuple[Change, ...], base: Resolution, head: Resolution,
                    head_snapshot: Snapshot, *, max_depth: int, max_nodes: int) -> dict:
    symbols = unique_symbols(head_snapshot)
    tests = {s.id: s for s in symbols.values()
             if s.kind != "CLASS" and s.name.rsplit(".", 1)[-1].startswith("test_") and is_test_file(s.location.path)}
    test_modules = {f"module:{m.name}": m.path for m in unique_modules(head_snapshot).values() if is_test_file(m.path)}
    graphs = {revision: DependencyGraph(tuple(e for e in result.edges if e.kind in {"calls", "constructs", "inherits"}))
              for revision, result in (("base", base), ("head", head))}
    # Import-only candidates are deliberately file-level, not fabricated test cases.
    imports = {}
    for revision, result in (("base", base), ("head", head)):
        by_target = defaultdict(list)
        for edge in result.edges:
            if edge.kind == "imports" and edge.source in test_modules:
                by_target[edge.target].append(edge)
        imports[revision] = by_target
    case_evidence, file_evidence = defaultdict(list), defaultdict(list)
    limited = False
    for change in changes:
        revisions = ("base",) if change.kind == "REMOVED" else ("head",) if change.kind == "ADDED" else ("head", "base")
        if change.symbol in tests:
            case_evidence[change.symbol].append({"changed_symbol": change.symbol, "revision": "head", "kind": "changed_test", "path": []})
        seen_tests, seen_files = set(), set()
        for revision in revisions:
            walk = graphs[revision].reverse_reachable(change.symbol, max_depth=max_depth, max_nodes=max_nodes)
            limited = limited or walk.truncated
            for dependent in walk.reachable:
                if dependent.node in tests and dependent.node not in seen_tests:
                    seen_tests.add(dependent.node)
                    case_evidence[dependent.node].append({"changed_symbol": change.symbol, "revision": revision,
                        "kind": "dependency_path", "path": [asdict(e) for e in dependent.path]})
            for edge in imports[revision].get(change.symbol, ()):
                path = test_modules[edge.source]
                if path not in seen_files:
                    seen_files.add(path)
                    file_evidence[path].append({"changed_symbol": change.symbol, "revision": revision,
                        "kind": "direct_import", "path": [asdict(edge)]})
    cases = [{"test_id": test_id, "location": asdict(tests[test_id].location), "status": "POTENTIAL_IMPACT",
              "reasons": reasons} for test_id, reasons in sorted(case_evidence.items())]
    files = [{"path": path, "status": "POTENTIAL_IMPACT", "reasons": reasons}
             for path, reasons in sorted(file_evidence.items())]
    return {"test_cases": cases, "import_only_files": files,
            "recommended_files": sorted(set(file_evidence) | {c["location"]["path"] for c in cases}),
            "truncated": limited,
            "method": "Name-based test discovery; versioned call/constructor/inheritance paths and direct test-module imports. Candidates are not predicted failures."}

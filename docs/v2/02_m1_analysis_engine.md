# M1 — Offline change intelligence engine

Status: Implemented and locally tested. This milestone is an isolated proof, not the deployed V2 product.

## How it works

1. Index two bounded, local Python source trees using the standard library AST. No repository modules are imported or executed.
2. Identify unique top-level function definitions and straightforward import bindings; retain source ranges.
3. Resolve supported direct calls and imports, separating uncertain bindings from resolved edges.
4. Compare fingerprints and signatures; check whether head call arguments bind against the old signature but fail against the new signature.
5. Traverse reverse dependencies (bounded BFS with visited nodes and explicit paths), using the base graph for removed definitions.
6. Emit a deterministic JSON report with source evidence, dependency paths, content digests and unresolved diagnostics.

The analysis package has no external dependencies. GitHub retrieval, LLMs, HTTP, and persistence are not part of M1.

## Run

From the repository root, with Python 3.10+ (validated with Python 3.12):

```sh
python -m unittest discover -s tests/unit -v
python -m analysis tests/fixtures/signature_change/base tests/fixtures/signature_change/head
```

Optional flags: `--max-depth 5 --max-nodes 200`. The output is JSON; redirect stdout to a report file if desired. Source paths and line ranges are relative to the corresponding snapshot root. The parser bounds each snapshot to 2,000 Python files, 1 MB per file and 20 MB of source; symlinks and standard ignored directories are skipped.

### Example

The fixture changes `bridge.call_mcp_tool(session, name, arguments)` to require keyword-only `timeout`. The unchanged direct caller in `agent.py:5` cannot bind to the new signature. The reverse graph traces `api:chat` through `agent:ask` to the changed function. Reachability is a potential impact, not proof of a failing route or test.

## Local validation

26 automated tests passed on Python 3.12.16. They cover signature compatibility, unchanged/fixed calls, removed imports, alias and shadowing handling, explicit monkey patches, unsupported scopes, parse failure, cycles and traversal limits, deterministic snapshots, CLI output, and non-execution of source.

Self-check used the 15 root Python files from GitOracle at commit `4c8dbc0cfd609ebda5c2e3cca0f3d0234518ed88`, copied into isolated local snapshots. The simulated edits below were NOT applied to the actual v1 source.

| Scenario | Changed symbols | VERIFIED_STATIC | POTENTIAL_IMPACT | UNRESOLVED |
|---|---:|---:|---:|---:|
| Synthetic signature fixture | 1 | 1 | 5 | 0 |
| Original GitOracle vs itself | 0 | 0 | 0 | 1668 |
| GitOracle: add required keyword-only timeout to call_mcp_tool | 1 | 0 | 1 | 1668 |
| GitOracle: add required keyword-only namespace to cache._make_key | 1 | 2 | 5 | 1668 |

In the last scenario, the changed definition was at `cache.py:31`, with incompatible calls at `cache.py:57` (`cached_get`) and `cache.py:77` (`invalidate`). The original callable accepted both calls; the simulated signature did not. The GitOracle snapshots each had 15 parsed modules and 109 resolved graph edges (including containment edges).

The `call_mcp_tool` scenario intentionally abstains: `api_server.py:164,170` mutates the imported module attribute at runtime. The analyzer identifies those writes as uncertainty rather than claiming a runtime failure. Direct imported-module attribute assignments/deletions and literal setattr/delattr are conservatively recognized, but indirect mutations are not comprehensively modeled.

UNRESOLVED counts are diagnostic entries across both revisions (not unique failed call sites, not accuracy, not a percentage); this includes third-party calls, class/nested scopes, dynamic behavior and other unsupported constructs. Review `diagnostics_by_snapshot` for counts by reason.

Core analysis in every scenario made **zero LLM and network calls** after files were obtained. The GitHub connector was used to acquire the original repository files for the self-check; future ingestion has its own request budget.

## Evidence contract

- **VERIFIED_STATIC:** supported static incompatibility conditional on the resolved binding model. It is not an observed runtime failure.
- **POTENTIAL_IMPACT:** reverse dependency path may be affected; no assertion that execution will fail.
- **UNRESOLVED:** unsupported, ambiguous or uncertain reference, parse problem, or traversal limit.

The report uses content SHA-256 digests for local snapshots, not Git commit SHAs. Binding checks do not prove function execution, type compatibility, behavioral correctness, or environment-dependent failures. Severity is a rule heuristic, not a probability.

## Remaining work

M2: broaden and evaluate supported package/relative imports and class-method resolution, add test mapping and more deleted-symbol cases, improve unsupported-feature coverage, quantify precision/recall on labeled fixtures, and add further regression tests. M1 deliberately leaves complex calls, nested scopes, decorators, indirect runtime mutation, external dependencies, arbitrary Python control flow and module-level execution order unsupported.

M3: GitHub ingestion tied to immutable commits, bounded fetches, cache, job orchestration, and API integration. M4–M6: developer UI, optional bounded explanation, deployment, and evaluation. No public demo or API integration is delivered by this milestone.

# GitOracle 2.0 — MVP Scope and Engineering Plan

M1 through M4 are implemented and locally validated. M5 covers deployment.
Development branch: `v2-development`
Baseline: GitOracle 1.0 on `main` (do not modify main during development)

## 1. Objective

Turn GitOracle from a GitHub metadata chatbot into an evidence-driven software change intelligence platform. The flagship capability is an explainable change-impact and compatibility report, not generic AI code review.

Primary user: a developer or small team evaluating a proposed change to a Python repository before review.

Core promise: show what changed, which code may be affected, what statically checkable incompatibilities were found, what tests may be relevant, and why. The report must remain useful without an LLM. Do not claim that static analysis predicts every runtime failure.

## 2. MVP user journeys

1. Enter the URL of a supported public GitHub repository.
2. Index a bounded immutable commit snapshot, or reuse its cached index.
3. Explore file/symbol relationships and evidence-grounded code search.
4. Choose two commits or a supported pull request.
5. Generate a change report: changed symbols, confirmed static incompatibilities, candidate impacted symbols/routes, suggested tests, unresolved analysis edges, and evidence links.
6. Optionally obtain an AI explanation from a compact structured report; the underlying findings remain visible without AI.

### Supported initial scope

- Public GitHub repositories, Python source, repository size/file-count caps configurable.
- One repository at a time; two immutable commit snapshots for comparison.
- Static Python module/import resolution and straightforward symbol-call resolution; unsupported/dynamic cases explicitly marked.
- Read-only GitHub operations; no automatic source-code changes, PR comments, merges, or arbitrary remote code execution in public deployment.
- Retain existing metadata tools as secondary features; do not rebuild them merely to add more agents.
- Private repositories, broad language support, automated changes, cross-repo dependency analysis, and arbitrary untrusted tests are deferred.

## 3. Architecture

```text
Web UI / CLI
  -> FastAPI request validation, authorization, rate limiting
  -> Analysis job orchestrator
       -> Snapshot fetcher (bounded GitHub access; resolved immutable SHA)
       -> AST parser + module/symbol index
       -> Import/call/test relationship resolver
       -> Snapshot difference engine
       -> Reverse dependency traversal
       -> Compatibility rules + test-impact estimator
       -> Evidence-backed report store
  -> Report API / dashboard
  -> Optional bounded LLM explanation
```

Separate the deterministic analysis core from GitHub access, HTTP handlers, storage, and LLM orchestration. Use adapters so the analysis can run against local fixtures without network/AI dependencies. Prefer a modular monolith initially, not microservices.

## 4. Analysis semantics

### Snapshot and graph

Each snapshot is tied to repo identity, commit SHA, parser version, and supported analysis configuration. Track files, modules, qualified symbols, definitions, call/import edges, and source ranges. Preserve unresolved/ambiguous relationships rather than guessing them. Build reverse dependency adjacency lists and traverse them with cycle detection, depth/node bounds, and recorded paths. Traversal cost is O(V+E) over the visited graph (excluding parsing and resolution).

### Comparison

Compare base and head snapshots using changed files and symbol signatures. Distinguish removed, added, and modified definitions; preserve base-era references to removed symbols and compare head-era call sites. Detect supported cases such as missing imports/symbols and missing newly required arguments. Avoid false certainty for decorators, dynamic imports, aliases, monkey patching, star arguments, and other ambiguous constructs.

Each finding includes: kind, severity, certainty/status, explanation, source ranges, base/head SHA, dependency path, and rule identifier. Severity is a configurable heuristic, not a probability of failure.

### Evidence categories

- VERIFIED_STATIC: incompatibility established by a supported static rule with resolved evidence; not a runtime test claim.
- POTENTIAL_IMPACT: reachable dependency, route, or test candidate; may not fail.
- UNRESOLVED: dynamic/ambiguous reference or unsupported syntax; not silently ignored.
- OBSERVED_TEST_FAILURE: only when attributable actual test/CI output exists for the corresponding revision and environment; not inferred by the LLM.

Test suggestions initially derive from resolved test references, imports, and relevant filenames. Do not claim guaranteed complete coverage. Future controlled evaluation can compare suggested tests with observed failures, using trusted fixtures and separately authorized isolated execution.

## 5. LLM/resource budget

- Core snapshot ingestion, parsing, diffing, graph traversal and report generation: zero LLM calls.
- Optional explanation: one compact schema-constrained call by default per completed report; explicit per-request token, timeout and retry budgets; cache on report hash + model/prompt version.
- Never require multiple API keys for the demo or rotate them to evade provider limits. Existing failover is only for authorized, independently configured backends subject to provider policies.
- Do not send entire repositories to a third-party LLM. Use limited evidence excerpts, with secret redaction and explicit warnings; treating repository text as untrusted data.
- Use bounded repository downloads/clones, immutable SHA cache, incremental parsing where sound, bounded workers, request quotas, cancellation, timeouts and eviction.
- Rerun relationship resolution where a changed definition may affect unchanged files. Incremental correctness takes priority over caching.
- Initial search: local symbol lookup and full-text/BM25-style retrieval, no paid embedding API. Semantic embeddings only if an evaluation supports the additional cost.
- Deployment should target low-traffic demo usage, not promise unlimited free hosting.

## 6. Recommended package layout (proposed)

```text
gitoracle/
  analysis/
    models.py
    parser.py
    resolver.py
    graph.py
    diff.py
    rules.py
    impact.py
    report.py
  ingestion/
    github.py
    snapshots.py
  services/
    analysis_service.py
    explanation_service.py
  tests/
    fixtures/
    unit/
    integration/
  docs/v2/
  frontend/
```

Retain and refactor the initial modules in staged commits; do not delete working v1 code before tests and migrations exist. Prefer standard library AST initially. A more capable parser/resolver must be justified by limitations found in tests.

## 7. Implementation milestones

1. **M1: Local deterministic proof.** Build two tiny fixture snapshots; extract qualified definitions and imports; create reverse dependency graph; compare function signature changes; emit JSON/CLI report. No GitHub, LLM or UI dependency.
2. **M2: Correctness and evidence.** Add import/call resolution, test mapping, deleted-symbol detection, dependency paths, unsupported-feature handling and fixture assertions.
3. **M3: API and repository ingestion.** Immutable commit snapshots, bounded fetching, disk/relational persistence, job states and caching, status/report endpoints; preserve authorization boundaries. Isolate V2 from v1's global monkey-patching, unsafe/path-dependent session history, permissive CORS defaults and sync calls in async path. Legacy chat remains separate until safely migrated.
4. **M4: Developer product.** Repository overview, evidence-linked code graph, base/head selection, impact report and optional explanations. No new complex UI until analysis is validated.
5. **M5: Production-minded demo.** Containerization, CI, deployment, health checks, observability and rate limits. Public deployment never executes arbitrary repository code.
6. **M6: Evaluation.** Reproducible benchmark dataset and baseline comparison, precision/recall of supported static findings and impacted-test candidates, unresolved-edge rate, analysis p50/p95, peak memory, cache hit rate, GitHub request count and LLM calls/tokens. Publish real measurements with fixture and language limitations.

## 8. Initial acceptance criteria

- Fixture with a newly required argument identifies a resolvable incompatible call site with source locations.
- Fixture with a removed imported symbol identifies the resolvable broken import.
- Unchanged code produces no spurious changed-symbol report.
- Cyclic graphs terminate; traversal bounds and unresolved edges are visible.
- Both snapshots are immutable and findings map to specific revisions.
- Report builds and tests run without an API key or network.
- Optional explanation failure does not prevent access to a deterministic report.
- No untrusted source execution during indexing or analysis.

## 9. Next task

The [analysis engine](02_m1_analysis_engine.md), [test impact rules](03_m2_correctness_and_test_impact.md), [job API](04_m3_api_and_ingestion.md) and [developer dashboard](05_m4_dashboard.md) now work together. The dashboard explains findings using rule messages, dependency paths and source links. Optional LLM explanations remain deferred.

M5 covers containerization, continuous integration and deployment of the single-worker V2 service. Preserve the offline sample and validate access controls, resource budgets and storage before opening the service to the public.

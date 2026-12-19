# M2 — Class-aware change intelligence and test impact

Status: Implemented and locally validated; ready for M3 ingestion/API integration. M2 extends the standalone analysis engine, not the original runtime or frontend.

## Implementation

- Qualified class and method identities, e.g. `payments.gateway:Gateway.charge`, with independent method fingerprints.
- Explicit absolute, aliased, dotted, and package-relative imports. Simple `from package import submodule` is supported only with an unambiguous indexed package/module binding.
- Single-inheritance lookup across known simple classes, class and instance methods, recognized builtin classmethod/staticmethod decorators, and explicit constructor argument binding.
- Straight-line once-assigned local receiver inference (e.g. `gateway = CardGateway(); gateway.charge(...)`). Reassignment, attribute mutation, escaping/aliasing and complex receivers reduce certainty.
- Virtual self/cls dispatch can contribute dependency edges but cannot establish a verified signature failure.
- Compatibility checks use the correct implicit receiver argument, a previously resolved base call, and the head signature. Removed called functions/methods require resolved base evidence plus an absent recognized head binding. Removed explicit class imports have their own rule. A rename is represented as removal + addition, not a guessed identity match.
- Changed implementation or default values produce potential dependency impact, not a fabricated runtime error.
- Test candidate selection uses bounded call/constructor/inheritance paths from both snapshots where relevant. Only tests still indexed in head are recommended. Direct imports by test modules provide separate file-level candidates. Tests are recognized by conventional names, not actual framework discovery.
- Report schema 1.1 retains M1 fields and adds resolution counts and `test_impact`. `test_impact.truncated` makes bounded traversal visible. No network, LLM, or execution of analyzed repository code.

## Reproduce

From the repository root, Python 3.10+ (validated with 3.12.16):

```sh
python -m unittest discover -s tests -v
python -m analysis tests/fixtures/change_pipeline/base tests/fixtures/change_pipeline/head
python -m analysis.benchmark tests/fixtures/change_pipeline/base tests/fixtures/change_pipeline/head --runs 20
```

62 tests passed (26 original M1, 35 M2 unit regressions, 1 end-to-end integration test). The integration test compares actual CLI JSON twice for determinism, asserts exact changed symbols/static findings/test recommendations, and independently executes **only** the intentionally authored, trusted local fixture's five tests on each revision. It never runs arbitrary checked-out repositories. The fixture head deliberately contains failing tests; do not treat it as a real application to fix. The unit runner excludes fixture directories by using normal package-based discovery.

## End-to-end validation

Fixture: a package with a payment gateway, subclass, checkout/refund functions, a fee function and shipping. The head version adds a required currency argument to an inherited method, renames a refund method without migrating its caller, and changes a fee default.

| Test | Base runtime | Head runtime | Recommended |
|---|---|---|---|
| Checkout | Pass | TypeError | Yes |
| Refund | Pass | AttributeError | Yes |
| Total | Pass | Assertion failure | Yes |
| Zero total | Pass | Pass | Yes |
| Shipping | Pass | Pass | No |

Analyzer report: 4 changed symbols, 2 VERIFIED_STATIC findings, 37 POTENTIAL_IMPACT graph entries, 15 UNRESOLVED diagnostics across both snapshots. Exactly 4 candidate test cases in one test file; all 3 observed failing tests were included. The passing zero-total test demonstrates why candidates are not predictions of failure.

Against the two deliberately labelled static incompatibilities in this fixture, precision and recall were 2/2 (100% on this fixture only). Candidate failure recall was 3/3; 3 of 4 selected tests actually failed. The fourth was relevant but passed; this ratio is not general test-selection precision. The default-value regression was correctly handled as potential impact rather than a statically verified failure. These small designed fixtures are not evidence of accuracy on arbitrary repositories.

Timing on the development execution environment, 20 sequential local index+analysis runs (not network, JSON serialization or runtime test execution): p50 15.69 ms, p95 21.07 ms. Zero LLM calls; zero network calls inside the core.

## GitOracle self-check

Used the same 15 original root Python files as M1, at commit `4c8dbc0cfd609ebda5c2e3cca0f3d0234518ed88`. Both versions analyzed the same unchanged local source snapshots; no original files were edited or executed.

| Per-snapshot indicator | M1 | M2 |
|---|---:|---:|
| Indexed definitions | 68 | 117 |
| Indexed call sites | 691 | 856 |
| Resolved callable sites (includes virtual candidate bindings) | 26 | 45 |
| Graph edges (call, import, containment, constructor, inheritance) | 109 | 185 |
| Diagnostics per snapshot | 834 | 992 |

M2's 45 resolved callable sites include 36 certain under the supported binding model and 9 virtual candidate sites. The number of diagnostics grew because the engine now inspects more source scopes; counts are diagnostic entries, not failures or a comparable accuracy denominator. Implicit object constructors may supply graph edges without a resolved callable signature, so resolution counts are not exhaustive.

Unchanged comparison: zero changed symbols, zero verified incompatibilities, zero potential impact entries. Local index+analysis latency (20 runs): M1 p50 391.14 ms / p95 467.13 ms; final M2 p50 505.50 ms / p95 634.79 ms. These are development-machine measurements rather than deployment SLAs.

Separate local simulation: adding required keyword-only `namespace` to `ConversationStore.__init__` at `conversation_store.py:36` produced one verified static finding with evidence at `agent_core.py:107`, in `GitOracleAgent.__init__`. It also produced six potential dependency entries; no test candidate was inferred. This edit was not applied to GitOracle itself. The earlier monkey patch around `call_mcp_tool` remains ambiguous.

## Known limits and next step

The implementation deliberately does not claim sound or complete analysis of Python. Complex/multiple inheritance, external base classes, metaclasses, custom lookup/new, dynamic decorators, local imports for actual call resolution, re-export chains, module execution order, arbitrary superclass dispatch, typed/field receivers, indirect aliases, dynamic mutation, star arguments and framework fixture/mock wiring remain limited or unresolved. Removed constructors with an implicit fallback, changed method dispatch kinds, or renamed methods with inherited replacements are not exhaustively checked. Test candidates may omit imports through unrelated modules, fixtures or dynamic execution. A deterministic static finding is still conditional on Python's runtime binding behavior, not an observed failure.

M3 should fetch bounded immutable GitHub revisions, cache indexed reports by SHA and analysis version/configuration, expose job/report endpoints in FastAPI, and keep all execution of untrusted code prohibited. Integrate the current JSON contract first; defer the UI, optional LLM summary and cloud deployment until that API flow is validated. M6 requires a larger independent labelled benchmark, resource profiling and precision/recall evaluation.

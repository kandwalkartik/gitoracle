# M3 — Immutable GitHub ingestion and deterministic REST API

The [M4 dashboard](05_m4_dashboard.md) uses this API. The V2 service intentionally runs independently of the legacy LLM chatbot (`api_server.py`). The old application and its session storage, mutable instrumentation and CORS settings are not migrated or exposed by V2.

## Architecture

```text
HTTP client -> FastAPI /api/v2/jobs -> bounded single-worker queue
  -> check repository is public -> resolve base/head to immutable commit SHAs
  -> lookup versioned report cache (SQLite)
  -> fetch recursive commit trees -> validate limits and source paths
  -> retrieve and verify Git blobs -> reuse identical blobs and cached snapshots
  -> Python AST / M2 comparison -> report with commit and tree SHAs
  -> SQLite report cache -> polling status / report endpoints
```

Repository contents are read-only data. V2 never checks out or executes repository code, runs user tests, calls an LLM, or sends code to an external model.

## Request handling for the V2 dashboard

V1's optional Groq backend rotates model clients. V2 makes zero model requests. It uses a bounded job queue, a single worker, one optional GitHub token and a cache keyed by immutable revisions. The worker checks current repository visibility and resolves the requested refs before consulting the report cache.

- `GET /api/v2/github/status` returns `token_configured` and `retry_after` in seconds. It respects the same service access key as the job API and uses no upstream calls.
- On a report cache miss, plan both snapshots and count unique Python blobs missing from the cached sources. If GitHub reports a positive but insufficient allowance, the job fails with `GITHUB_QUOTA_LOW` before any blob downloads. Smaller comparisons can still run. This check estimates demand at that moment. Other clients may consume the allowance concurrently.
- On exhaustion, the worker honors the later applicable GitHub reset or retry deadline, with a 60-second fallback when the server gives no usable timing. A successful final response still counts toward the report. The cooldown is per process and disappears on restart. There are no automatic GitHub retries.
- During the pause, already queued jobs fail locally with `GITHUB_RATE_LIMIT`. New submissions receive HTTP 429 with a `Retry-After` header. Completed jobs, cached reports by ID and the sample remain readable. Invalid GitHub credentials return a separate job error, `GITHUB_AUTH`.

## Start the API

From the root of the `v2-development` branch:

```sh
python -m pip install -r requirements-v2.txt
python -m uvicorn v2_api:app --host 127.0.0.1 --port 8000 --workers 1 --no-proxy-headers
```

Open http://127.0.0.1:8000/docs for the interactive API. Run this instead of the V1 API (or use a different port). No key is required to start; the dedicated service deliberately does not import V1's configuration. To use a GitHub token, set `GITORACLE_V2_GITHUB_TOKEN` in your environment before starting. Use a dedicated, least-privilege token restricted to public repositories, not a token granting private-repository access. Never send a token in the analysis request body.

### Compare two commits, branches or tags

```json
POST /api/v2/jobs
{
  "repository": "https://github.com/kandwalkartik/gitoracle",
  "base": "main",
  "head": "v2-development",
  "max_depth": 5,
  "max_nodes": 20
}
```

The example uses a lower traversal node cap for the large main-to-V2 comparison. The API defaults to 100 for smaller changes. The request returns HTTP 202 with a job ID, status URL and current state. The worker resolves moving refs at execution time, not at submission time. For an explicitly reproducible comparison, supply full 40-character commit SHAs. A branch, tag, or SHA is resolved once and subsequent reads use its immutable tree and blob identifiers. Base and head are compared directly; no merge simulation is performed.

Alternatively provide `{"repository":"owner/repo","pull_request":42}`. The PR must have both base and head in the same public repository; fork PRs and private repos are rejected.

| Endpoint | Result |
|---|---|
| GET /health | liveness, no LLM required |
| POST /api/v2/jobs | 202 accepted, validated request |
| GET /api/v2/jobs/{id} | queued, running, cancelling, succeeded, failed, cancelled |
| GET /api/v2/jobs/{id}/report | 200 report; 409 not ready; 410 expired |
| DELETE /api/v2/jobs/{id} | request cooperative cancellation |

IDs are random UUIDs. Status contains sanitized errors, measured GitHub request count, snapshot/blob/report cache hits, elapsed worker time in ms and zero LLM calls. Reports contain M2 findings, dependency paths, recommended tests, source locations and base/head Git commit and tree SHAs. The inner core's `analysis_limits.github_calls` remains zero: it measures only M2, whereas job metrics measure ingestion.

## Cache and resource budgets

- One worker per process, four accepted active/queued jobs maximum; one Uvicorn worker is required for this demo.
- 12 global and 4 per-client admissions per rolling minute; 8 KB streamed request-body cap. Polling endpoints are not yet rate-limited.
- 120-second cooperative per-job deadline, HTTP connect/read timeouts, a maximum of 220 GitHub requests per job, 20,000 tree entries, 100 regular Python files per snapshot, 256 KB per file, 4 MB total raw and decoded source per snapshot. Limits are constructor configuration in `ingestion/github.py` and `services/analysis_service.py`.
- Explicitly reject truncated trees, out-of-budget snapshots and invalid blobs instead of producing partial results. Git blob byte length and Git SHA-1 object identity are checked. Symlinks, submodules, hidden/build/venv directories and non-Python files are excluded; no repository paths are written to disk.
- 1,200 indexed definitions and 8,000 indexed calls per snapshot. Change count × traversal node cap must be at most 20,000. Reject oversized analysis rather than silently truncate input; graph traversal truncation remains in the report.
- 64 MB logical SQLite cache, 100 entries, 12 MB maximum single entry, 24-hour TTL, least-recently-accessed eviction; 200 job history entries with terminal-first eviction. SQLite file/WAL allocation is not a physical disk quota. Keep the DB on a private local writable directory or a persistent volume and provision disk space.
- Snapshot cache keys include repository ID/name, commit/tree SHA, ingestion version and limits. Report keys additionally include engine version and max_depth/max_nodes. A cache hit still resolves the current refs and rechecks repository visibility. A restarted service restores completed jobs and cached reports; unfinished jobs become interrupted rather than silently rerunning.
- No automatic retries against GitHub rate limits. Learn remaining allowance from upstream headers and expose Retry-After when provided. Anonymous requests have a low shared quota; a single read-only public-scope GitHub token is recommended for cold comparisons, not multiple LLM keys. See [GitHub rate limits](https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api).
- Only a fixed GitHub API origin and GET endpoints are used; redirects are refused. See [commit](https://docs.github.com/en/rest/commits/commits), [tree](https://docs.github.com/en/rest/git/trees), [blob](https://docs.github.com/en/rest/git/blobs) and [pull request](https://docs.github.com/en/rest/pulls/pulls) endpoint documentation.

Environment variables (all optional locally):

| Variable | Purpose |
|---|---|
| GITORACLE_V2_DB | absolute or relative SQLite path; default .gitoracle_v2/analysis.sqlite3 |
| GITORACLE_V2_GITHUB_TOKEN | dedicated public-only read token for upstream requests |
| GITORACLE_V2_API_KEY | optional shared server access key, sent as X-GitOracle-Key header |
| GITORACLE_V2_ALLOWED_ORIGINS | comma-separated explicit frontend origins; no wildcard |

Keep local default on loopback. The shared access key is not multi-user identity/authorization; job IDs are opaque but not an ownership mechanism. Previous public snapshots/reports may persist until eviction even if repo visibility changes later. The public-only check prevents new jobs using cached analysis after visibility changes. Use a public-only upstream token because access revocation may race a fetch. Do not expose this demo to the internet until M5 deployment/rate-limit/authentication review; requests are bounded but AST work and in-flight HTTP requests cannot be forcibly cancelled immediately.

## Validation

```sh
python -m unittest discover -s tests -v
python -m tests.integration.smoke_http
```

All 83 automated suite tests passed (62 existing M1/M2, 16 new API integration, 5 storage tests). New tests cover ref movement, immutable SHA evidence, PR selection/fork rejection, cached visibility recheck, corruption and path validation, size/rate limits, request validation, CORS/shared-key protection, queue/cancellation, restart persistence and cache eviction.

The optional loopback smoke runs an actual Uvicorn server, uses HTTP requests to submit and poll a job, and retrieves the M2 report twice. A controlled HTTPX transport simulates GitHub REST responses using the existing trusted M2 source fixture and real Git blob hashes. It does not make live GitHub calls; the execution environment does not have direct GitHub REST network access.

| Fixture result | Cold | Repeat |
|---|---:|---:|
| Simulated GitHub HTTP requests | 14 | 3 |
| Reused identical source blobs | 5 | 0 |
| Report cache hit | No | Yes |
| Worker elapsed, one local smoke (ms) | 34.54 | 24.46 |
| Verified static findings | 2 | 2 |
| Recommended test cases | 4 | 4 |
| LLM requests | 0 | 0 |

The warmer run rechecks repository and refs, then serves the exact same report. Changing traversal settings forces report recomputation but reuses both cached snapshots (3 upstream calls). Local timings use a simulated upstream, not real internet latency or a performance SLA. M2's independent trusted runtime fixture still passes: three actual failing tests were included among four recommended candidates. Returned reports do not label candidates as observed failures.

## Actual GitOracle source replay

An additional offline REST replay used the real repository tree manifests from GitHub for `main` at `5ffd08a4b65f12234f0b5cefd729741bba2a6139` and the M3 implementation commit `f01e5cdd5c3507f9d8ee6141613fb5c897eaef5b`. All 79 Python file instances (15 base, 64 head) were verified against the returned Git blob SHA and sizes before serving their bytes to the test transport. This validates the full API pipeline against actual committed source bytes without sending an external request for each blob.

| Real source replay | Cold | Repeat |
|---|---:|---:|
| Simulated GitHub HTTP requests | 62 | 3 |
| Shared blob reuses | 22 | 0 |
| Report cache hit | No | Yes |
| Worker elapsed (ms, local replay) | 1350.49 | 50.01 |
| LLM calls | 0 | 0 |

With `max_nodes=20`, the comparison returned 261 changed symbols, 944 potential-impact entries, 3,597 unresolved diagnostics across both snapshots and zero verified static incompatibilities. The head adds many analyzer/test/fixture files; 93 name-based test candidates are not a count of real failing tests. The report's JSON HTTP payload was approximately 1.87 MB. M4 should summarize/filter the report instead of rendering every diagnostic at once. The underlying Python resolution limitations remain documented in M2.

A cold comparison of these two revisions requires an estimated 62 actual GitHub REST calls (57 unique blobs + 5 metadata/tree requests), more than the published 60 request/hour anonymous quota, so use **one** suitably restricted read-only GitHub token for this example; the warm comparison requires only three metadata/ref requests. Live upstream network validation is still pending. No LLM API key is necessary.

## Dashboard follow-up

The [M4 dashboard](05_m4_dashboard.md) is available on the same local server. The counts above describe the earlier M3 revisions. Replaying the dashboard stabilization snapshot against the original 15 Python files on main with simulated GitHub responses required 65 requests on a cold cache and 3 on a report cache hit. With an initial allowance of 60, the preflight stopped after 5 metadata and tree requests, before downloading blobs. Counts depend on the revisions, cache and repository. No live token was used for this replay.

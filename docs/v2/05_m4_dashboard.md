# M4 — GitOracle change impact dashboard

The V2 FastAPI process serves both the dashboard and the job API. The interface uses plain HTML, CSS, JavaScript modules and SVG. It needs no frontend build, CDN, separate development server or LLM key. The original chatbot remains separate.

## Start locally

Use the project root on `v2-development` with a Python 3.10+ virtual environment.

```sh
python -m pip install -r requirements-v2.txt
python -m uvicorn v2_api:app --host 127.0.0.1 --port 8000 --workers 1 --no-proxy-headers
```

Open [the dashboard](http://127.0.0.1:8000/). The [OpenAPI explorer](http://127.0.0.1:8000/docs) remains available.

## A one-minute walkthrough

1. The **Sample report** loads a bundled comparison from the payment fixtures. It uses zero GitHub requests. Choose **Incompatible signature** to inspect the old and new definitions and the unchanged caller. The new signature requires a keyword-only `currency` argument.
2. In **Impact map**, select `Gateway.charge`, then **Trace impact**. Follow the path through `checkout` to `test_checkout`. The suggested test is a candidate to rerun. The analysis does not execute repository code or predict a test failure.
3. Select **New analysis** and **Use GitOracle as an example** to compare `main` with `v2-development`. You can also enter a public repository and two refs, or a pull request from the same repository. The initial UI limits are five levels and 20 nodes per change. **Run analysis** starts a live GitHub comparison.
4. While the worker runs, the page polls the local job API. It can request cancellation. Once complete, evidence links open the relevant GitHub file at its recorded commit and line range. Use **Export JSON** to retain the report.

## Existing jobs and credentials

- For a job created through the API, select **Open job** and paste the job ID. A link such as `http://127.0.0.1:8000/#<job-id>` opens the same record. Use the original working directory or the same `GITORACLE_V2_DB` to preserve access after restarting. Reports can expire after 24 hours or be evicted earlier. Reopening a job never submits a comparison.
- **Run history** keeps the last known status and request metadata for up to 20 jobs opened in this browser profile and origin. Reopen an entry to refresh its state. Settings can clear this list without deleting server data.
- Set `GITORACLE_V2_GITHUB_TOKEN` only in the environment of the API process for larger comparisons. Restart after changing it. The optional dashboard key prompt is for `GITORACLE_V2_API_KEY`, a separate service access key held in page memory. See [M3 configuration and limits](04_m3_api_and_ingestion.md).

## Reading a report

**Compatibility** lists verified findings under the supported Python static rules. **Impact paths** count paths from changed symbols to possible dependents. A dependent can occur under more than one change. **Test impact** separates candidate cases from test files with direct imports. **Diagnostics** includes unresolved references, traversal limits and resolution coverage. Zero verified issues cannot establish runtime correctness.

The map previews selected paths, with up to four nodes per column on the overview and eight in the expanded view. Intermediate steps can be collapsed. Use the expanded graph's change selector and paginated path list for full recorded evidence. Search the report with Ctrl+K or Cmd+K. Search displays up to 40 matches at once. Each detail list has its own filter.

## Verification and maintenance

```sh
python -m unittest discover -s tests -q
python -m tests.integration.smoke_http
node --test tests/dashboard.test.mjs
```

The Python checks use a simulated GitHub upstream. The optional graph tests use Node 22.7+ and its built-in test runner. Regenerate the bundled sample after fixture or schema changes with `python -m services.build_sample`. The bundled Inter and DM Mono font subsets include their OFL licenses in `dashboard/fonts/`.

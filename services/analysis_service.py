"""Bounded job queue; workers fetch and analyze source without executing it."""
from __future__ import annotations

from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
import logging
import threading
import time
from typing import Callable
from uuid import uuid4

import httpx

from analysis import analyze, index_sources
from analysis.diff import compare_symbols
from ingestion.github import AnalysisError, GitHubClient, GitHubCooldown, Limits
from ingestion.snapshots import SNAPSHOT_CACHE_VERSION, SnapshotReader
from services.storage import Store, cache_key

# Bump when engine semantics / report schema change.
ENGINE_CACHE_VERSION = "m2-report-1.1-m3-v1"
TERMINAL = {"succeeded", "failed", "cancelled"}
log = logging.getLogger(__name__)


def default_http_client(token: str | None = None) -> httpx.Client:
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "GitOracle-V2",
               "X-GitHub-Api-Version": "2022-11-28"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return httpx.Client(headers=headers, timeout=httpx.Timeout(10.0, connect=5.0), follow_redirects=False, trust_env=False)


class AnalysisJobs:
    """One bounded worker avoids cache stampedes and uncontrolled parallel requests."""
    def __init__(self, store: Store, client_factory: Callable[[], httpx.Client], *,
                 limits: Limits = Limits(), max_pending: int = 4, job_timeout: int = 120,
                 submissions_per_minute: int = 12, per_client_per_minute: int = 4):
        if min(max_pending, job_timeout, submissions_per_minute, per_client_per_minute) < 1:
            raise ValueError("Admission limits must be positive")
        self.store, self.client_factory, self.limits = store, client_factory, limits
        self.max_pending, self.job_timeout = max_pending, job_timeout
        self.global_limit, self.per_client_limit = submissions_per_minute, per_client_per_minute
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="gitoracle-analysis")
        self.lock = threading.RLock()
        self.events: dict[str, threading.Event] = {}
        self.admissions: deque[tuple[float, str]] = deque()
        self.github_cooldown = GitHubCooldown()
        self.closed = False

    def submit(self, request: dict, client: str) -> dict:
        with self.lock:
            if self.closed:
                raise AnalysisError("UNAVAILABLE", "Analysis service is shutting down")
            self.github_cooldown.check()
            now = time.monotonic()
            while self.admissions and self.admissions[0][0] <= now - 60:
                self.admissions.popleft()
            if len(self.admissions) >= self.global_limit or sum(ip == client for _, ip in self.admissions) >= self.per_client_limit:
                raise AnalysisError("SUBMISSION_RATE_LIMIT", "Too many analysis requests; retry in a minute", 60)
            if len(self.events) >= self.max_pending:
                raise AnalysisError("QUEUE_FULL", "Analysis queue is full; retry later", 5)
            job_id, event = uuid4().hex, threading.Event()
            self.store.add_job(job_id, request)
            self.events[job_id] = event
            self.admissions.append((now, client))
            self.pool.submit(self._run, job_id, request, event)
            # Return a persisted state, possibly already running.
            return self.store.job(job_id)

    def status(self, job_id: str) -> dict | None:
        return self.store.job(job_id)

    def cancel(self, job_id: str) -> dict | None:
        with self.lock:
            job = self.store.job(job_id)
            if job is None or job["status"] in TERMINAL:
                return job
            event = self.events.get(job_id)
            if event is not None:
                event.set()
                self.store.update_job(job_id, "cancelling")
            return self.store.job(job_id)

    def report(self, job_id: str) -> dict | None:
        job = self.store.job(job_id)
        if job is None:
            return None
        if job["status"] != "succeeded":
            raise AnalysisError("REPORT_NOT_READY", "Analysis report is not available")
        report = self.store.get("report", job["report_key"])
        if report is None:
            raise AnalysisError("REPORT_EXPIRED", "Analysis report expired or was evicted; submit a new job")
        return report

    def close(self) -> None:
        with self.lock:
            self.closed = True
            for event in self.events.values():
                event.set()
        self.pool.shutdown(wait=True, cancel_futures=False)

    def _run(self, job_id: str, request: dict, event: threading.Event) -> None:
        start = time.monotonic()
        metrics = {"github_requests": 0, "snapshot_cache_hits": 0, "blob_cache_hits": 0,
                   "report_cache_hit": False, "llm_calls": 0}
        github = reader = None

        def checkpoint():
            if event.is_set():
                raise AnalysisError("CANCELLED", "Analysis was cancelled")
            if time.monotonic() - start > self.job_timeout:
                raise AnalysisError("JOB_TIMEOUT", "Analysis exceeded its time budget")

        def current_metrics() -> dict:
            if github is not None:
                metrics["github_requests"] = github.requests
            if reader is not None:
                metrics["snapshot_cache_hits"] = reader.snapshot_cache_hits
                metrics["blob_cache_hits"] = reader.blob_cache_hits
            metrics["elapsed_ms"] = round((time.monotonic() - start) * 1000, 2)
            return metrics

        try:
            with self.lock:
                checkpoint()
                self.store.update_job(job_id, "running")
            with self.client_factory() as client:
                github = GitHubClient(client, self.limits, checkpoint, self.github_cooldown)
                repo = github.repository(request["repository"])
                if request["pull_request"] is not None:
                    base_ref, head_ref = github.pull_request(repo, request["pull_request"])
                else:
                    base_ref, head_ref = request["base"], request["head"]
                base_rev = github.revision(repo, base_ref)
                head_rev = base_rev if base_ref == head_ref else github.revision(repo, head_ref)
                key = cache_key([ENGINE_CACHE_VERSION, SNAPSHOT_CACHE_VERSION, repo.id, repo.full_name,
                    asdict(base_rev), asdict(head_rev), request["max_depth"], request["max_nodes"], asdict(self.limits)])
                cached = self.store.get("report", key)
                metrics["report_cache_hit"] = cached is not None
                if cached is None:
                    reader = SnapshotReader(github, self.store)
                    base_sources, head_sources = reader.load_pair(repo, base_rev, head_rev)
                    checkpoint()
                    base = index_sources(base_sources)
                    head = base if base_rev == head_rev else index_sources(head_sources)
                    for snapshot in (base, head):
                        if (sum(len(m.symbols) for m in snapshot.modules) > 1200
                                or sum(len(m.calls) for m in snapshot.modules) > 8000):
                            raise AnalysisError("ANALYSIS_LIMIT", "Snapshot exceeds supported definition or call-site budget")
                    if len(compare_symbols(base, head)) * request["max_nodes"] > 20000:
                        raise AnalysisError("ANALYSIS_LIMIT", "Comparison exceeds impact budget; reduce max_nodes or narrow the change")
                    checkpoint()
                    report = analyze(base, head, max_depth=request["max_depth"], max_nodes=request["max_nodes"])
                    checkpoint()
                    report["repository"] = {"full_name": repo.full_name, "id": repo.id,
                                            "url": f"https://github.com/{repo.full_name}"}
                    report["base"]["commit_sha"] = base_rev.sha
                    report["head"]["commit_sha"] = head_rev.sha
                    report["base"]["tree_sha"] = base_rev.tree_sha
                    report["head"]["tree_sha"] = head_rev.tree_sha
                    self.store.put("report", key, report)
                with self.lock:
                    checkpoint()
                    self.store.update_job(job_id, "succeeded", report_key=key, metrics=current_metrics())
        except AnalysisError as exc:
            with self.lock:
                cancelled = event.is_set() or exc.code == "CANCELLED"
                error = {"code": "CANCELLED" if cancelled else exc.code,
                         "message": "Analysis was cancelled" if cancelled else exc.message}
                if exc.retry_after is not None and not cancelled:
                    error["retry_after"] = exc.retry_after
                self.store.update_job(job_id, "cancelled" if cancelled else "failed", error=error, metrics=current_metrics())
        except Exception:
            log.exception("Analysis job failed internally")
            with self.lock:
                self.store.update_job(job_id, "failed", error={"code": "INTERNAL", "message": "Analysis failed internally"},
                                      metrics=current_metrics())
        finally:
            with self.lock:
                self.events.pop(job_id, None)

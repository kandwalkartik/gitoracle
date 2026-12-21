"""GitHub quota handling with deterministic REST responses and no live requests."""
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import time
import unittest
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from ingestion.github import GitHubCooldown, Limits
from tests.integration.test_v2_api import FakeGitHub, JOB, finished
from v2_api import create_app

JOBS = "/api/v2/jobs"
STATUS = "/api/v2/github/status"


class QuotaTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "test.db"
        self.github = FakeGitHub()

    def client(self, handler, **options):
        def factory():
            return httpx.Client(transport=httpx.MockTransport(handler))
        return TestClient(create_app(db_path=self.path, client_factory=factory, **options))

    def run_job(self, client, params=JOB):
        response = client.post(JOBS, json=params)
        self.assertEqual(response.status_code, 202, response.text)
        return finished(client, response.json()["id"])

    def test_status_uses_local_config_only_and_obeys_service_auth(self):
        with patch.dict("os.environ", GITORACLE_V2_GITHUB_TOKEN="test-token"):
            with self.client(self.github.handle, access_key="service") as client:
                self.assertEqual(client.get(STATUS).status_code, 401)
                result = client.get(STATUS, headers={"X-GitOracle-Key": "service"})
                self.assertEqual(result.json(), {"token_configured": True, "retry_after": 0})
                self.assertEqual(result.headers["cache-control"], "no-store")
        with patch.dict("os.environ", GITORACLE_V2_GITHUB_TOKEN="  "):
            with self.client(self.github.handle) as client:
                self.assertFalse(client.get(STATUS).json()["token_configured"])
        self.assertEqual(self.github.calls, [])

    def test_too_few_requests_avoids_all_blob_downloads_but_allows_smaller_job(self):
        def handle(request):
            response = self.github.handle(request)
            if "/git/trees/" in request.url.path:
                response.headers["X-RateLimit-Remaining"] = "7"
                response.headers["X-RateLimit-Reset"] = str(int(time.time()) + 90)
            return response
        with self.client(handle) as client:
            first = self.run_job(client)
            self.assertEqual(first["error"]["code"], "GITHUB_QUOTA_LOW")
            self.assertIn("9 more", first["error"]["message"])
            self.assertIn("7 remain", first["error"]["message"])
            self.assertGreater(first["error"]["retry_after"], 0)
            self.assertEqual(first["metrics"]["github_requests"], 5)
            self.assertFalse(any("/blobs/" in path for path in self.github.calls))
            self.assertEqual(self.run_job(client, dict(JOB, head="main"))["status"], "succeeded")

    def test_counts_unique_blobs_and_allows_exact_budget(self):
        with self.client(self.github.handle, limits=Limits(max_requests=14)) as client:
            state = self.run_job(client)
            self.assertEqual(state["status"], "succeeded")
            self.assertEqual(state["metrics"]["github_requests"], 14)
            self.assertEqual(state["metrics"]["blob_cache_hits"], 5)

    def test_cached_head_provides_blobs_for_uncached_base(self):
        with self.client(self.github.handle) as client:
            self.assertEqual(self.run_job(client, dict(JOB, base="feature"))["status"], "succeeded")
            state = self.run_job(client)
            self.assertEqual(state["status"], "succeeded")
            self.assertEqual(state["metrics"]["snapshot_cache_hits"], 1)
            self.assertEqual(state["metrics"]["github_requests"], 6)

    def test_local_budget_stops_before_any_download(self):
        with self.client(self.github.handle, limits=Limits(max_requests=13)) as client:
            state = self.run_job(client)
            self.assertEqual(state["error"]["code"], "REQUEST_BUDGET")
            self.assertEqual(state["metrics"]["github_requests"], 5)

    def test_success_using_last_request_still_returns_report_during_cooldown(self):
        def handle(request):
            result = self.github.handle(request)
            if len(self.github.calls) == 14:
                result.headers.update({"X-RateLimit-Remaining": "0",
                                       "X-RateLimit-Reset": str(int(time.time()) + 200)})
            return result
        with self.client(handle) as client:
            state = self.run_job(client)
            self.assertEqual(state["status"], "succeeded")
            blocked = client.post(JOBS, json=JOB)
            self.assertEqual(blocked.status_code, 429)
            self.assertGreater(int(blocked.headers["retry-after"]), 100)
            self.assertEqual(client.get(state["report_url"]).status_code, 200)
            self.assertEqual(client.get("/dashboard/sample.json").status_code, 200)
            self.assertEqual(len(self.github.calls), 14)

    def test_primary_limit_in_middle_of_job_uses_reset(self):
        def handle(request):
            result = self.github.handle(request)
            result.headers.update({"X-RateLimit-Remaining": "0",
                                   "X-RateLimit-Reset": str(int(time.time()) + 120)})
            return result
        with self.client(handle) as client:
            error = self.run_job(client)["error"]
            self.assertEqual(error["code"], "GITHUB_RATE_LIMIT")
            self.assertGreater(error["retry_after"], 100)
            self.assertEqual(len(self.github.calls), 1)

    def test_queued_and_new_jobs_do_not_hit_upstream_again(self):
        entered, release = threading.Event(), threading.Event()
        self.github.block = (entered, release)
        self.github.rate_limit = True
        with self.client(self.github.handle) as client:
            try:
                first = client.post(JOBS, json=JOB).json()
                self.assertTrue(entered.wait(3))
                second = client.post(JOBS, json=JOB).json()
            finally:
                release.set()
            self.assertEqual(finished(client, first["id"])["error"]["retry_after"], 30)
            queued = finished(client, second["id"])
            self.assertEqual(queued["error"]["code"], "GITHUB_RATE_LIMIT")
            self.assertEqual(queued["metrics"]["github_requests"], 0)
            self.assertGreater(client.get(STATUS).json()["retry_after"], 0)
            self.assertEqual(client.post(JOBS, json=JOB).status_code, 429)
            self.assertEqual(len(self.github.calls), 1)

    def test_forbidden_permission_error_and_invalid_token_do_not_poison_queue(self):
        replies = iter([httpx.Response(403, json={"message": "Access denied"}),
                        httpx.Response(401, json={"message": "private details"})])
        with self.client(lambda request: next(replies)) as client:
            self.assertEqual(self.run_job(client)["error"]["code"], "GITHUB_NOT_ACCESSIBLE")
            failed = self.run_job(client)
            self.assertEqual(failed["error"]["code"], "GITHUB_AUTH")
            self.assertNotIn("private details", str(failed))
            self.assertEqual(client.get(STATUS).json()["retry_after"], 0)

    def test_secondary_limit_without_retry_header_waits_one_minute(self):
        with self.client(lambda request: httpx.Response(403, json={"message": "Secondary rate limit"})) as client:
            state = self.run_job(client)
            self.assertEqual(state["error"]["retry_after"], 60)
            self.assertEqual(client.post(JOBS, json=JOB).status_code, 429)

    def test_deadline_only_extends_and_expires_without_sleeping(self):
        cooldown = GitHubCooldown()
        with patch("ingestion.github.time.monotonic", return_value=10):
            cooldown.pause(60)
            cooldown.pause(5)
        with patch("ingestion.github.time.monotonic", return_value=69.5):
            self.assertEqual(cooldown.retry_after(), 1)
        with patch("ingestion.github.time.monotonic", return_value=70):
            self.assertEqual(cooldown.retry_after(), 0)
            cooldown.check()

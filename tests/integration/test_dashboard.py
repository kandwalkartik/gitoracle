"""Same-origin V2 dashboard, sample consistency and API separation."""
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from fastapi.testclient import TestClient

from services.build_sample import sample
from tests.integration.test_v2_api import FakeGitHub, JOB, finished
from v2_api import create_app


class DashboardTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.github = FakeGitHub()
        app = create_app(db_path=Path(directory.name) / "test.db",
                         access_key="test-service-key", client_factory=self.github.client)
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.client = stack.enter_context(TestClient(app))

    def test_dashboard_assets_and_docs(self):
        home = self.client.get("/")
        self.assertEqual(home.status_code, 200)
        self.assertIn('src="/dashboard/app.js?v=2"', home.text)
        self.assertIn("script-src 'self'", home.headers["content-security-policy"])
        self.assertNotIn("test-service-key", home.text)
        for asset, mime in (("style.css", "text/css"), ("mark.svg", "image/svg+xml"),
                            ("app.js", "javascript"), ("graph.js", "javascript"),
                            ("ui.js", "javascript")):
            with self.subTest(asset=asset):
                response = self.client.get("/dashboard/" + asset)
                self.assertEqual(response.status_code, 200)
                self.assertIn(mime, response.headers["content-type"])
                self.assertEqual(response.headers["cache-control"], "no-cache")
                cached = self.client.get("/dashboard/" + asset, headers={"If-None-Match": response.headers["etag"]})
                self.assertEqual(cached.status_code, 304)
                self.assertEqual(cached.headers["cache-control"], "no-cache")
        for font in ("mono", "ui", "ui-bold"):
            self.assertEqual(self.client.get(f"/dashboard/fonts/{font}.woff").content[:4], b"wOFF")
        self.assertEqual(self.client.get("/docs").status_code, 200)
        self.assertEqual(self.client.get("/dashboard/%2e%2e/v2_api.py").status_code, 404)
        self.assertFalse(self.github.calls)

    def test_sample_matches_fixture_and_does_not_submit_a_job(self):
        bundled = self.client.get("/dashboard/sample.json").json()
        fresh = sample()
        self.assertEqual(bundled["sources"], fresh["sources"])
        report = bundled["report"]
        self.assertEqual(report["summary"], fresh["report"]["summary"])
        self.assertEqual(report["analysis_limits"]["llm_calls"], 0)
        self.assertEqual(report["test_impact"], fresh["report"]["test_impact"])
        self.assertFalse(self.github.calls)

    def test_api_still_requires_key_and_returns_source_evidence(self):
        path = "/api/v2/jobs"
        self.assertEqual(self.client.get("/").status_code, 200)
        self.assertEqual(self.client.post(path, json=JOB).status_code, 401)
        self.assertFalse(self.github.calls)
        self.client.headers["X-GitOracle-Key"] = "test-service-key"
        state = finished(self.client, self.client.post(path, json=JOB).json()["id"])
        response = self.client.get(state["report_url"])
        self.assertEqual(response.json()["repository"]["full_name"], "demo/payments")
        self.assertTrue(response.json()["head"]["commit_sha"])
        del self.client.headers["X-GitOracle-Key"]
        self.assertEqual(self.client.get(state["report_url"]).status_code, 401)

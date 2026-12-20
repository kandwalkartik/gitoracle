"""HTTP -> job -> GitHub REST fixture -> snapshots -> analysis -> SQLite report."""
from __future__ import annotations

import base64
from collections import Counter
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import time
import unittest

import httpx
from fastapi.testclient import TestClient

from ingestion.github import Limits, git_blob_sha
from v2_api import create_app

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "change_pipeline"
BASE, HEAD = "a" * 40, "b" * 40
TREE = {BASE: "c" * 40, HEAD: "d" * 40}
REPO = {"id": 123, "full_name": "demo/payments", "private": False, "visibility": "public"}
JOB = {"repository": "https://github.com/demo/payments", "base": "main", "head": "feature"}


class FakeGitHub:
    def __init__(self):
        self.calls = []
        self.refs = {"main": BASE, "feature": HEAD}
        self.blobs = {}
        self.trees = {}
        self.private = False
        self.fork = False
        self.truncated = False
        self.corrupt = False
        self.dynamic_path = False
        self.rate_limit = False
        self.block = None
        for revision, commit in (("base", BASE), ("head", HEAD)):
            root = FIXTURE / revision
            files = []
            for path in sorted(root.rglob("*.py")):
                raw = path.read_bytes()
                blob = git_blob_sha(raw)
                self.blobs[blob] = raw
                files.append({"path":path.relative_to(root).as_posix(), "mode":"100644", "type":"blob",
                              "size":len(raw), "sha":blob})
            # A Python-named symlink is opaque, never dereferenced.
            files.append({"path":"link.py","mode":"120000","type":"blob","size":3,"sha":"e"*40})
            self.trees[TREE[commit]] = files

    def client(self):
        return httpx.Client(transport=httpx.MockTransport(self.handle), follow_redirects=False)

    def handle(self, request):
        assert request.method == "GET" and request.url.host == "api.github.com"
        path = request.url.path
        self.calls.append(path)
        prefix = "/repos/demo/payments"
        if self.block is not None and path == prefix:
            entered, release = self.block
            entered.set()
            if not release.wait(5):
                raise AssertionError("fixture worker did not unblock")
        if self.rate_limit:
            return httpx.Response(429, headers={"Retry-After":"30","X-RateLimit-Remaining":"0"}, json={})
        if path == prefix:
            return httpx.Response(200,json={**REPO,"private":self.private,"visibility":"private" if self.private else "public"})
        if path == prefix + "/pulls/42":
            return httpx.Response(200,json={"base":{"sha":BASE,"repo":REPO},
                "head":{"sha":HEAD,"repo":{**REPO,"id":456 if self.fork else REPO["id"]}}})
        if path.startswith(prefix + "/git/commits/"):
            commit = path.rsplit("/",1)[1]
            if commit in TREE:
                return httpx.Response(200,json={"sha":commit,"tree":{"sha":TREE[commit]}})
        if path.startswith(prefix + "/commits/"):
            commit = self.refs.get(path[len(prefix + "/commits/"):])
            if commit:
                return httpx.Response(200,json={"sha":commit,"commit":{"tree":{"sha":TREE[commit]}}})
        if path.startswith(prefix + "/git/trees/"):
            tree = path.rsplit("/",1)[1]
            if tree in self.trees:
                assert request.url.params["recursive"] == "1"
                entries = self.trees[tree]
                if self.dynamic_path:
                    entries = [dict(entries[0],path="../outside.py"),*entries[1:]]
                return httpx.Response(200,json={"sha":tree,"truncated":self.truncated,"tree":entries})
        if path.startswith(prefix + "/git/blobs/"):
            sha = path.rsplit("/",1)[1]
            if sha in self.blobs:
                raw = self.blobs[sha]
                return httpx.Response(200,json={"sha":sha,"size":len(raw),"encoding":"base64",
                    "content":base64.b64encode(raw+b"x" if self.corrupt else raw).decode()})
        return httpx.Response(404,json={})


def finished(client, job_id):
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        response = client.get(f"/api/v2/jobs/{job_id}")
        assert response.status_code == 200, response.text
        state = response.json()
        if state["status"] in {"succeeded","failed","cancelled"}:
            return state
        time.sleep(.01)
    raise AssertionError("job did not finish")


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db = Path(self.temp.name)/"analysis.sqlite3"
        self.fake = FakeGitHub()

    def app(self, **kwargs):
        return create_app(db_path=self.db, client_factory=self.fake.client,
                          submissions_per_minute=40, per_client_per_minute=40, **kwargs)

    def submit(self, client, data=None):
        response = client.post("/api/v2/jobs",json=JOB if data is None else data)
        self.assertEqual(response.status_code,202,response.text)
        return response.json()["id"]

    def test_full_api_workflow_and_persistent_cache(self):
        with TestClient(self.app()) as client:
            self.assertEqual(client.get("/health").json()["llm_required"],False)
            first = self.submit(client)
            status = finished(client,first)
            self.assertEqual(status["status"],"succeeded",status)
            report = client.get(status["report_url"]).json()
            self.assertEqual(report["repository"]["full_name"],"demo/payments")
            self.assertEqual(report["base"]["commit_sha"],BASE)
            self.assertEqual(report["head"]["commit_sha"],HEAD)
            self.assertEqual(report["summary"]["VERIFIED_STATIC"],2)
            self.assertEqual(report["summary"]["changed_symbols"],4)
            self.assertEqual(len(report["test_impact"]["test_cases"]),4)
            self.assertEqual(report["test_impact"]["recommended_files"],["tests/test_payments.py"])
            self.assertEqual(status["metrics"]["llm_calls"],0)
            self.assertEqual(status["metrics"]["github_requests"],14)
            self.assertEqual(status["metrics"]["blob_cache_hits"],5)
            self.assertFalse(status["metrics"]["report_cache_hit"])
            self.assertEqual(len(set(self.fake.calls)),len(self.fake.calls))
            before = len(self.fake.calls)
            second = finished(client,self.submit(client))
            self.assertEqual(second["status"],"succeeded",second)
            self.assertTrue(second["metrics"]["report_cache_hit"])
            self.assertEqual(len(self.fake.calls)-before,3)
            self.assertEqual(client.get(second["report_url"]).json(),report)
            third = finished(client,self.submit(client,{**JOB,"max_nodes":99}))
            self.assertEqual(third["status"],"succeeded",third)
            self.assertFalse(third["metrics"]["report_cache_hit"])
            self.assertEqual(third["metrics"]["snapshot_cache_hits"],2)
            self.assertEqual(third["metrics"]["github_requests"],3)
        # Restart the API using the same database.
        with TestClient(self.app()) as client:
            self.assertEqual(client.get(f"/api/v2/jobs/{first}/report").json(),report)
            fourth = finished(client,self.submit(client))
            self.assertTrue(fourth["metrics"]["report_cache_hit"])
            self.assertEqual(fourth["metrics"]["github_requests"],3)

    def test_same_repository_pr(self):
        with TestClient(self.app()) as client:
            state = finished(client,self.submit(client,{"repository":"demo/payments","pull_request":42}))
            self.assertEqual(state["status"],"succeeded",state)
            report = client.get(state["report_url"]).json()
            self.assertEqual((report["base"]["commit_sha"],report["head"]["commit_sha"]),(BASE,HEAD))
            self.assertIn("/repos/demo/payments/git/commits/"+BASE,self.fake.calls)

    def test_branch_movement_invalidates_report_cache(self):
        with TestClient(self.app()) as client:
            first = finished(client,self.submit(client))
            self.assertEqual(first["status"],"succeeded",first)
            self.fake.refs["feature"] = BASE
            second = finished(client,self.submit(client))
            self.assertEqual(second["status"],"succeeded",second)
            self.assertFalse(second["metrics"]["report_cache_hit"])
            self.assertEqual(client.get(second["report_url"]).json()["summary"]["changed_symbols"],0)

    def test_private_repository_rejected_before_ingestion(self):
        self.fake.private = True
        with TestClient(self.app()) as client:
            state=finished(client,self.submit(client))
            self.assertEqual(state["error"]["code"],"PUBLIC_ONLY")
            self.assertEqual(len(self.fake.calls),1)
            self.assertEqual(client.get(state["status_url"]+"/report").status_code,409)

    def test_cached_public_repo_not_reused_after_visibility_change(self):
        with TestClient(self.app()) as client:
            self.assertEqual(finished(client,self.submit(client))["status"],"succeeded")
            self.fake.private = True
            state = finished(client,self.submit(client))
            self.assertEqual(state["error"]["code"],"PUBLIC_ONLY")
            self.assertFalse(state["metrics"]["report_cache_hit"])

    def test_fork_pr_rejected(self):
        self.fake.fork = True
        with TestClient(self.app()) as client:
            state=finished(client,self.submit(client,{"repository":"demo/payments","pull_request":42}))
            self.assertEqual(state["error"]["code"],"PR_FORK_UNSUPPORTED")
            self.assertEqual(len(self.fake.calls),2)

    def test_tree_truncation_fails_closed(self):
        self.fake.truncated = True
        with TestClient(self.app()) as client:
            state=finished(client,self.submit(client))
            self.assertEqual(state["error"]["code"],"TREE_INCOMPLETE")
            self.assertFalse(any("/git/blobs/" in p for p in self.fake.calls))

    def test_blob_verification(self):
        self.fake.corrupt = True
        with TestClient(self.app()) as client:
            state=finished(client,self.submit(client))
            self.assertEqual(state["error"]["code"],"BLOB_MISMATCH")

    def test_path_validation(self):
        self.fake.dynamic_path = True
        with TestClient(self.app()) as client:
            state=finished(client,self.submit(client))
            self.assertEqual(state["error"]["code"],"INVALID_PATH")

    def test_rate_limit_fails_without_automatic_retries(self):
        self.fake.rate_limit = True
        with TestClient(self.app()) as client:
            state=finished(client,self.submit(client))
            self.assertEqual(state["error"]["code"],"GITHUB_RATE_LIMIT")
            self.assertEqual(state["error"]["retry_after"],30)
            self.assertEqual(len(self.fake.calls),1)

    def test_request_budget(self):
        with TestClient(self.app(limits=Limits(max_requests=3))) as client:
            state=finished(client,self.submit(client))
            self.assertEqual(state["error"]["code"],"REQUEST_BUDGET")
            self.assertEqual(state["metrics"]["github_requests"],3)

    def test_source_budget(self):
        with TestClient(self.app(limits=Limits(max_files=1))) as client:
            state=finished(client,self.submit(client))
            self.assertEqual(state["error"]["code"],"SOURCE_LIMIT")
            self.assertFalse(any("/git/blobs/" in p for p in self.fake.calls))

    def test_bad_request_and_unknown_job(self):
        with TestClient(self.app()) as client:
            for data in ({**JOB,"repository":"https://evil.com/demo/payments"}, {**JOB,"base":"../secret"},
                         {**JOB,"pull_request":42}, {**JOB,"max_nodes":201}, {**JOB,"token":"do-not-echo"},
                         {"repository":"demo/payments","base":"main"}):
                with self.subTest(data=data):
                    reply=client.post("/api/v2/jobs",json=data)
                    self.assertEqual(reply.status_code,422,reply.text)
                    self.assertNotIn("do-not-echo",reply.text)
            self.assertEqual(client.get("/api/v2/jobs/"+"0"*32).status_code,404)
            self.assertEqual(client.post("/api/v2/jobs",content=b"x"*9000).status_code,413)
            self.assertFalse(self.fake.calls)

    def test_authentication_and_cors(self):
        with TestClient(self.app(access_key="test-private-key",allowed_origins=("https://demo.example",))) as client:
            self.assertEqual(client.post("/api/v2/jobs",json=JOB).status_code,401)
            client.headers["X-GitOracle-Key"]="test-private-key"
            self.assertEqual(finished(client,self.submit(client))["status"],"succeeded")
            allowed=client.options("/api/v2/jobs",headers={"Origin":"https://demo.example","Access-Control-Request-Method":"POST"})
            blocked=client.options("/api/v2/jobs",headers={"Origin":"https://other.example","Access-Control-Request-Method":"POST"})
            self.assertEqual(allowed.headers.get("Access-Control-Allow-Origin"),"https://demo.example")
            self.assertIsNone(blocked.headers.get("Access-Control-Allow-Origin"))

    def test_queue_bound_and_cancellation(self):
        entered, release = threading.Event(), threading.Event()
        self.fake.block = (entered,release)
        with TestClient(self.app(max_pending=1)) as client:
            try:
                job = self.submit(client)
                self.assertTrue(entered.wait(3))
                self.assertEqual(client.get(f"/api/v2/jobs/{job}/report").status_code,409)
                second = client.post("/api/v2/jobs",json=JOB)
                self.assertEqual(second.status_code,429)
                self.assertEqual(second.json()["detail"]["code"],"QUEUE_FULL")
                cancel=client.delete(f"/api/v2/jobs/{job}")
                self.assertEqual(cancel.json()["status"],"cancelling")
            finally:
                release.set()
            state = finished(client,job)
            self.assertEqual(state["status"],"cancelled")
            self.assertEqual(client.get(state["status_url"]+"/report").status_code,409)

    def test_service_submission_rate_limit(self):
        app=create_app(db_path=self.db,client_factory=self.fake.client,submissions_per_minute=1,per_client_per_minute=1)
        with TestClient(app) as client:
            self.assertEqual(finished(client,self.submit(client))["status"],"succeeded")
            reply=client.post("/api/v2/jobs",json=JOB)
            self.assertEqual(reply.status_code,429)
            self.assertEqual(reply.json()["detail"]["code"],"SUBMISSION_RATE_LIMIT")
            self.assertEqual(reply.headers["retry-after"],"60")

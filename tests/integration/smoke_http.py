"""Optional real loopback HTTP smoke test, with a mocked GitHub REST upstream.

Run: python -m tests.integration.smoke_http
"""
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import socket
import threading
import time

import httpx
import uvicorn

from tests.integration.test_v2_api import FakeGitHub, JOB
from v2_api import create_app


def wait_for_job(client, job):
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        response = client.get(job["status_url"])
        response.raise_for_status()
        state = response.json()
        if state["status"] in {"succeeded", "failed", "cancelled"}:
            assert state["status"] == "succeeded", state
            return state
        time.sleep(.02)
    raise AssertionError("Job did not finish")


def main():
    with TemporaryDirectory() as directory:
        fake = FakeGitHub()
        app = create_app(db_path=Path(directory)/"test.sqlite", client_factory=fake.client)
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(128)
        port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning", lifespan="on"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 8
            while not server.started and time.monotonic() < deadline:
                time.sleep(.02)
            assert server.started, "Uvicorn did not start"
            with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=5, trust_env=False) as client:
                assert client.get("/health").status_code == 200
                submission = client.post("/api/v2/jobs", json=JOB)
                assert submission.status_code == 202
                cold = wait_for_job(client, submission.json())
                result = client.get(cold["report_url"])
                result.raise_for_status()
                report = result.json()
                assert report["summary"]["VERIFIED_STATIC"] == 2
                assert len(report["test_impact"]["test_cases"]) == 4
                assert cold["metrics"]["github_requests"] == 14
                submission = client.post("/api/v2/jobs", json=JOB)
                assert submission.status_code == 202
                warm = wait_for_job(client, submission.json())
                assert warm["metrics"]["report_cache_hit"] and warm["metrics"]["github_requests"] == 3
                assert client.get(warm["report_url"]).json() == report
                print(json.dumps({"cold":cold["metrics"], "warm":warm["metrics"], "summary":report["summary"],
                                  "recommended_test_cases":len(report["test_impact"]["test_cases"])}, indent=2))
        finally:
            server.should_exit = True
            thread.join(10)
            listener.close()
            assert not thread.is_alive()


if __name__ == "__main__":
    main()

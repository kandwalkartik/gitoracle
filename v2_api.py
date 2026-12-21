"""GitOracle V2 deterministic REST API. Run: uvicorn v2_api:app --host 127.0.0.1."""
from __future__ import annotations

from contextlib import asynccontextmanager
import hmac
import os
from pathlib import Path
from typing import Annotated, Callable
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ingestion.github import AnalysisError, Limits, normalize_repository, validate_ref
from services.analysis_service import AnalysisJobs, default_http_client
from services.storage import Store

MAX_BODY = 8192


class DashboardFiles(StaticFiles):
    """Revalidate local UI modules together when the developer updates a checkout."""
    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        # ES modules require a JavaScript MIME type even on hosts with custom file associations.
        if path.endswith(".js") and response.status_code == 200:
            response.headers["Content-Type"] = "text/javascript; charset=utf-8"
        return response


class JobRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    repository: str = Field(min_length=3, max_length=240)
    base: str | None = Field(default=None, min_length=1, max_length=200)
    head: str | None = Field(default=None, min_length=1, max_length=200)
    pull_request: int | None = Field(default=None, strict=True, ge=1, le=2_147_483_647)
    max_depth: int = Field(default=5, strict=True, ge=0, le=8)
    max_nodes: int = Field(default=100, strict=True, ge=1, le=200)

    @field_validator("repository")
    @classmethod
    def repository_name(cls, value: str) -> str:
        return normalize_repository(value)

    @field_validator("base", "head")
    @classmethod
    def git_ref(cls, value: str | None) -> str | None:
        return validate_ref(value) if value is not None else None

    @model_validator(mode="after")
    def comparison_mode(self):
        if self.pull_request is not None:
            if self.base is not None or self.head is not None:
                raise ValueError("Choose either pull_request or base and head")
        elif self.base is None or self.head is None:
            raise ValueError("Provide both base and head, or a pull_request")
        return self


class BodyLimit:
    """Bound actual streamed job request bodies, not just Content-Length."""
    def __init__(self, app, limit: int = MAX_BODY):
        self.app, self.limit = app, limit

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] != "POST" or scope["path"] != "/api/v2/jobs":
            return await self.app(scope, receive, send)
        body = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            chunk = message.get("body", b"")
            if len(body) + len(chunk) > self.limit:
                return await JSONResponse({"detail": {"code": "BODY_LIMIT", "message": "Request body is too large"}},
                                          status_code=413)(scope, receive, send)
            body.extend(chunk)
            if not message.get("more_body", False):
                break
        delivered = False

        async def replay():
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": bytes(body), "more_body": False}
            return await receive()

        await self.app(scope, replay, send)


def _public_job(job: dict) -> dict:
    value = {k: v for k, v in job.items() if k != "report_key"}
    value["status_url"] = f"/api/v2/jobs/{job['id']}"
    value["report_url"] = f"/api/v2/jobs/{job['id']}/report" if job["status"] == "succeeded" else None
    return value


def _error(exc: AnalysisError) -> HTTPException:
    status = {"QUEUE_FULL": 429, "SUBMISSION_RATE_LIMIT": 429, "GITHUB_RATE_LIMIT": 429, "UNAVAILABLE": 503,
              "REPORT_NOT_READY": 409, "REPORT_EXPIRED": 410}.get(exc.code, 500)
    headers = {"Retry-After": str(exc.retry_after)} if exc.retry_after is not None else None
    return HTTPException(status, detail={"code": exc.code, "message": exc.message}, headers=headers)


def create_app(*, db_path: str | Path | None = None, client_factory: Callable[[], httpx.Client] | None = None,
               limits: Limits = Limits(), access_key: str | None = None, allowed_origins: tuple[str, ...] = (),
               max_pending: int = 4, job_timeout: int = 120, submissions_per_minute: int = 12,
               per_client_per_minute: int = 4, cache_bytes: int = 64_000_000) -> FastAPI:
    path = db_path or os.getenv("GITORACLE_V2_DB", ".gitoracle_v2/analysis.sqlite3")
    token = os.getenv("GITORACLE_V2_GITHUB_TOKEN", "").strip() or None
    factory = client_factory or (lambda: default_http_client(token))
    key = access_key if access_key is not None else os.getenv("GITORACLE_V2_API_KEY")
    origins = allowed_origins or tuple(x.strip() for x in os.getenv("GITORACLE_V2_ALLOWED_ORIGINS", "").split(",") if x.strip())
    if "*" in origins:
        raise ValueError("Explicit CORS origins are required")

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        store = Store(path, cache_bytes=cache_bytes)
        application.state.jobs = AnalysisJobs(store, factory, limits=limits, max_pending=max_pending,
            job_timeout=job_timeout, submissions_per_minute=submissions_per_minute,
            per_client_per_minute=per_client_per_minute)
        try:
            yield
        finally:
            application.state.jobs.close()

    application = FastAPI(title="GitOracle V2 Analysis API", version="2.0.0", lifespan=lifespan,
                          description="Public GitHub change-impact analysis without an LLM.")
    application.add_middleware(BodyLimit)
    if origins:
        application.add_middleware(CORSMiddleware, allow_origins=list(origins),
                                   allow_methods=["GET", "POST", "DELETE"], allow_headers=["Content-Type", "X-GitOracle-Key"],
                                   allow_credentials=False)

    @application.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        # Do not echo raw request inputs (including accidentally supplied secrets).
        return JSONResponse(status_code=422, content={"detail": {"code": "INVALID_REQUEST", "message": "Invalid request fields",
            "fields": [{"location": [str(x) for x in error["loc"]], "type": error["type"]} for error in exc.errors()]}})

    def authenticate(presented: Annotated[str | None, Header(alias="X-GitOracle-Key")] = None):
        if key and (not presented or not hmac.compare_digest(presented.encode(), key.encode())):
            raise HTTPException(401, detail={"code": "UNAUTHORIZED", "message": "A valid service access key is required"})

    router = APIRouter(prefix="/api/v2", dependencies=[Depends(authenticate)])

    def jobs(request: Request) -> AnalysisJobs:
        return request.app.state.jobs

    def require(job: dict | None) -> dict:
        if job is None:
            raise HTTPException(404, detail={"code": "JOB_NOT_FOUND", "message": "Analysis job not found"})
        return _public_job(job)

    @application.get("/health")
    def health():
        return {"status": "ok", "engine": "GitOracle M2", "llm_required": False}

    @router.get("/github/status")
    def github_status(request: Request):
        """Local configuration only. No GitHub requests or credential validation."""
        return JSONResponse({"token_configured": bool(token),
                             "retry_after": jobs(request).github_cooldown.retry_after()},
                            headers={"Cache-Control": "no-store"})

    @router.post("/jobs", status_code=202)
    def submit(body: JobRequest, request: Request):
        try:
            client = request.client.host if request.client else "unknown"
            return require(jobs(request).submit(body.model_dump(), client))
        except AnalysisError as exc:
            raise _error(exc) from None

    @router.get("/jobs/{job_id}")
    def status(job_id: UUID, request: Request):
        return require(jobs(request).status(job_id.hex))

    @router.get("/jobs/{job_id}/report")
    def report(job_id: UUID, request: Request):
        try:
            result = jobs(request).report(job_id.hex)
            if result is None:
                raise HTTPException(404, detail={"code": "JOB_NOT_FOUND", "message": "Analysis job not found"})
            return result
        except AnalysisError as exc:
            raise _error(exc) from None

    @router.delete("/jobs/{job_id}")
    def cancel(job_id: UUID, request: Request):
        return require(jobs(request).cancel(job_id.hex))

    application.include_router(router)

    ui = Path(__file__).resolve().parent / "dashboard"

    @application.get("/", include_in_schema=False)
    def dashboard():
        return FileResponse(ui / "index.html", headers={
            "Cache-Control": "no-cache",
            "Content-Security-Policy": (
                "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                "connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
            ),
            "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff",
        })

    application.mount("/dashboard", DashboardFiles(directory=ui), name="dashboard")
    return application


app = create_app()

"""Read-only GitHub REST adapter, with bounded requests and immutable references."""
from __future__ import annotations

import base64
import binascii
import hashlib
import io
import json
import math
import re
import threading
import time
import tokenize
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Callable
from urllib.parse import quote, urlsplit

import httpx

from analysis.parser import SKIP_DIRS

API_ORIGIN = "https://api.github.com"
SHA = re.compile(r"[0-9a-f]{40}")
OWNER = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})")
REPO = re.compile(r"[A-Za-z0-9_.-]{1,100}")
REF = re.compile(r"[A-Za-z0-9_./-]{1,200}")


class AnalysisError(Exception):
    def __init__(self, code: str, message: str, retry_after: int | None = None):
        super().__init__(message)
        self.code, self.message, self.retry_after = code, message, retry_after


def normalize_repository(value: str) -> str:
    value = value.strip()
    if value.startswith("https://"):
        parts = urlsplit(value)
        if (parts.netloc.lower() != "github.com" or parts.query or parts.fragment
                or not parts.path.startswith("/")):
            raise ValueError("Only https://github.com/owner/repository URLs are accepted")
        value = parts.path[1:].removesuffix("/")
    pieces = value.split("/")
    if (len(pieces) != 2 or not OWNER.fullmatch(pieces[0]) or not REPO.fullmatch(pieces[1])
            or pieces[1] in {".", ".."} or pieces[1].endswith(".git")):
        raise ValueError("Use owner/repository or its canonical GitHub URL")
    return value.lower()


def validate_ref(ref: str) -> str:
    if (not REF.fullmatch(ref) or ".." in ref or "//" in ref or ref.startswith(("/", "-"))
            or ref.endswith(("/", ".")) or any(p in {".", ".."} for p in ref.split("/"))):
        raise ValueError("Use a commit SHA, branch, or tag name (simple Git ref syntax)")
    return ref


def sha(value: object) -> str:
    if not isinstance(value, str) or not SHA.fullmatch(value):
        raise AnalysisError("UPSTREAM_INVALID", "GitHub returned an invalid object SHA")
    return value


def git_blob_sha(raw: bytes) -> str:
    return hashlib.sha1(f"blob {len(raw)}\0".encode() + raw).hexdigest()


@dataclass(frozen=True)
class Limits:
    max_files: int = 100
    max_file_bytes: int = 256_000
    max_total_bytes: int = 4_000_000
    max_tree_entries: int = 20_000
    max_requests: int = 220
    max_response_bytes: int = 8_000_000

    def __post_init__(self):
        if not (1 <= self.max_files <= 2000 and 1 <= self.max_file_bytes <= 1_000_000
                and self.max_file_bytes <= self.max_total_bytes <= 20_000_000
                and 1 <= self.max_tree_entries <= 100_000 and 1 <= self.max_requests <= 500
                and 1024 <= self.max_response_bytes <= 10_000_000):
            raise ValueError("Invalid ingestion limits")


@dataclass(frozen=True)
class Repository:
    full_name: str
    id: int

    @property
    def endpoint(self) -> str:
        return f"/repos/{self.full_name}"


@dataclass(frozen=True)
class Revision:
    sha: str
    tree_sha: str


@dataclass(frozen=True)
class SourceFile:
    path: str
    blob_sha: str
    size: int


def _seconds(value: str) -> int | None:
    # GitHub supplies integer counts, seconds and epoch timestamps.
    if value.isascii() and value.isdecimal() and len(value) <= 12:
        return int(value)
    return None


class GitHubCooldown:
    """Share one monotonic retry deadline across jobs using the same credential."""
    def __init__(self):
        self._lock = threading.Lock()
        self._until = 0.0

    def pause(self, seconds: int) -> None:
        with self._lock:
            self._until = max(self._until, time.monotonic() + seconds)

    def retry_after(self) -> int:
        with self._lock:
            return max(0, math.ceil(self._until - time.monotonic()))

    def check(self) -> None:
        delay = self.retry_after()
        if delay:
            raise AnalysisError("GITHUB_RATE_LIMIT", "GitHub request allowance exhausted", delay)


class GitHubClient:
    def __init__(self, client: httpx.Client, limits: Limits, checkpoint: Callable[[], None],
                 cooldown: GitHubCooldown | None = None):
        self.client, self.limits, self.checkpoint = client, limits, checkpoint
        self.cooldown = cooldown or GitHubCooldown()
        self.requests = 0
        self.remaining: int | None = None
        self.reset_at: int | None = None

    def _reset_delay(self) -> int | None:
        if self.reset_at is None:
            return None
        delay = math.ceil(self.reset_at - time.time())
        return delay if delay > 0 else None

    def _observe_quota(self, response: httpx.Response) -> None:
        headers = response.headers
        self.remaining = _seconds(headers.get("x-ratelimit-remaining", ""))
        self.reset_at = _seconds(headers.get("x-ratelimit-reset", ""))
        retry = _seconds(headers.get("retry-after", ""))
        status = response.status_code
        limited = status == 429 or (status == 403 and (self.remaining == 0 or retry is not None))
        if status == 403 and not limited:
            # Some secondary limits only identify themselves in GitHub's message.
            # Inspect a bounded prefix, never return the provider's raw error.
            prefix = next(response.iter_bytes(chunk_size=4096), b"").lower()
            limited = b"rate limit" in prefix
        if limited or self.remaining == 0:
            # A 200 with zero left is still useful. Block the *next* request.
            reset = self._reset_delay() if self.remaining == 0 else None
            delay = max(retry or 0, reset or 0) or 60
            self.cooldown.pause(delay)
            if limited:
                raise AnalysisError("GITHUB_RATE_LIMIT", "GitHub rate limit reached", delay)

    def check_blob_budget(self, count: int) -> None:
        """Each uncached unique blob costs one more request, even at depth 0."""
        if not count:
            return
        self.cooldown.check()
        if self.requests + count > self.limits.max_requests:
            raise AnalysisError("REQUEST_BUDGET", "Comparison exceeds the per-job GitHub request budget")
        if self.remaining is not None and count > self.remaining:
            # Other, smaller jobs may still fit. Do not start a global cooldown.
            raise AnalysisError("GITHUB_QUOTA_LOW",
                f"Need {count} more GitHub requests for uncached files, but only {self.remaining} remain.",
                self._reset_delay())

    def _json(self, path: str, *, params: dict | None = None) -> dict:
        self.checkpoint()
        self.cooldown.check()
        if self.requests >= self.limits.max_requests:
            raise AnalysisError("REQUEST_BUDGET", "GitHub request budget exceeded; choose a smaller repository")
        self.requests += 1
        try:
            # Never follow redirects or use URLs supplied by repository content.
            with self.client.stream("GET", API_ORIGIN + path, params=params, follow_redirects=False) as response:
                self._observe_quota(response)
                if response.status_code == 401:
                    raise AnalysisError("GITHUB_AUTH", "GitHub rejected the server credential")
                if response.status_code in {403, 404}:
                    raise AnalysisError("GITHUB_NOT_ACCESSIBLE", "Public repository, revision or object is unavailable")
                if response.status_code != 200:
                    raise AnalysisError("GITHUB_UPSTREAM", f"GitHub returned HTTP {response.status_code}")
                data = bytearray()
                for chunk in response.iter_bytes():
                    self.checkpoint()
                    if len(data) + len(chunk) > self.limits.max_response_bytes:
                        raise AnalysisError("RESPONSE_LIMIT", "GitHub response exceeds the configured limit")
                    data.extend(chunk)
            payload = json.loads(data)
        except (httpx.RequestError, httpx.StreamError):
            raise AnalysisError("GITHUB_NETWORK", "GitHub request failed or timed out") from None
        except (ValueError, UnicodeError, RecursionError):
            raise AnalysisError("UPSTREAM_INVALID", "GitHub returned invalid JSON") from None
        if not isinstance(payload, dict):
            raise AnalysisError("UPSTREAM_INVALID", "GitHub returned an unexpected response")
        return payload

    def repository(self, name: str) -> Repository:
        data = self._json(f"/repos/{normalize_repository(name)}")
        if data.get("private") is not False or data.get("visibility", "public") != "public":
            raise AnalysisError("PUBLIC_ONLY", "Only public repositories are supported")
        try:
            canonical = normalize_repository(data["full_name"])
            identifier = data["id"]
            if type(identifier) is not int or identifier <= 0:
                raise ValueError()
        except (KeyError, ValueError, TypeError, AttributeError):
            raise AnalysisError("UPSTREAM_INVALID", "GitHub returned invalid repository metadata") from None
        return Repository(canonical, identifier)

    def revision(self, repo: Repository, ref: str) -> Revision:
        ref = validate_ref(ref)
        if SHA.fullmatch(ref):
            data = self._json(f"{repo.endpoint}/git/commits/{ref}")
            if sha(data.get("sha")) != ref:
                raise AnalysisError("UPSTREAM_INVALID", "Commit response does not match the requested SHA")
            tree = data.get("tree")
        else:
            data = self._json(f"{repo.endpoint}/commits/{quote(ref, safe='')}")
            commit = data.get("commit")
            tree = commit.get("tree") if isinstance(commit, dict) else None
        return Revision(sha(data.get("sha")), sha(tree.get("sha") if isinstance(tree, dict) else None))

    def pull_request(self, repo: Repository, number: int) -> tuple[str, str]:
        data = self._json(f"{repo.endpoint}/pulls/{number}")
        refs = []
        for side in ("base", "head"):
            item = data.get(side)
            remote = item.get("repo") if isinstance(item, dict) else None
            # Fork PRs are deliberately not supported: immutable objects must
            # belong to the same public repository identity.
            if not isinstance(remote, dict) or remote.get("id") != repo.id or remote.get("private") is not False:
                raise AnalysisError("PR_FORK_UNSUPPORTED", "Only same-public-repository pull requests are supported")
            refs.append(sha(item.get("sha")))
        return refs[0], refs[1]

    def files(self, repo: Repository, revision: Revision) -> tuple[SourceFile, ...]:
        data = self._json(f"{repo.endpoint}/git/trees/{revision.tree_sha}", params={"recursive": "1"})
        if sha(data.get("sha")) != revision.tree_sha or data.get("truncated") is not False:
            raise AnalysisError("TREE_INCOMPLETE", "GitHub tree is truncated or does not match the commit; comparison refused")
        entries = data.get("tree")
        if not isinstance(entries, list) or len(entries) > self.limits.max_tree_entries:
            raise AnalysisError("TREE_LIMIT", "Repository tree exceeds the configured entry limit")
        result, seen, total = [], set(), 0
        for item in entries:
            if not isinstance(item, dict):
                raise AnalysisError("UPSTREAM_INVALID", "Invalid tree entry")
            path = item.get("path")
            if not isinstance(path, str) or not path.endswith(".py"):
                continue
            p = PurePosixPath(path)
            if (p.is_absolute() or ".." in p.parts or p.as_posix() != path or "\\" in path
                    or len(path) > 512 or any(ord(c) < 32 for c in path)):
                raise AnalysisError("INVALID_PATH", "Repository contains an unsupported source path")
            if any(part.startswith(".") or part in SKIP_DIRS for part in p.parts[:-1]):
                continue
            # Symlinks and submodules are never dereferenced.
            if item.get("type") != "blob" or item.get("mode") not in {"100644", "100755"}:
                continue
            size = item.get("size")
            if type(size) is not int or size < 0 or size > self.limits.max_file_bytes:
                raise AnalysisError("SOURCE_LIMIT", "A Python source file is too large or lacks valid size metadata")
            if path in seen:
                raise AnalysisError("UPSTREAM_INVALID", "Duplicate Python path in GitHub tree")
            seen.add(path)
            total += size
            if len(seen) > self.limits.max_files or total > self.limits.max_total_bytes:
                raise AnalysisError("SOURCE_LIMIT", "Python snapshot exceeds file-count or byte limits")
            result.append(SourceFile(path, sha(item.get("sha")), size))
        return tuple(sorted(result, key=lambda file: file.path))

    def blob(self, repo: Repository, file: SourceFile) -> bytes:
        data = self._json(f"{repo.endpoint}/git/blobs/{file.blob_sha}")
        if sha(data.get("sha")) != file.blob_sha or data.get("encoding") != "base64":
            raise AnalysisError("UPSTREAM_INVALID", "GitHub blob metadata does not match the tree")
        content = data.get("content")
        if not isinstance(content, str):
            raise AnalysisError("UPSTREAM_INVALID", "GitHub returned invalid blob content")
        try:
            raw = base64.b64decode("".join(content.split()), validate=True)
        except (ValueError, binascii.Error):
            raise AnalysisError("UPSTREAM_INVALID", "GitHub returned invalid blob encoding") from None
        if len(raw) != file.size or len(raw) != data.get("size") or git_blob_sha(raw) != file.blob_sha:
            raise AnalysisError("BLOB_MISMATCH", "GitHub blob size or content hash does not match immutable tree")
        return raw


def decode_source(raw: bytes) -> str:
    try:
        encoding, _ = tokenize.detect_encoding(io.BytesIO(raw).readline)
        return raw.decode(encoding)
    except (UnicodeError, SyntaxError, LookupError):
        raise AnalysisError("SOURCE_ENCODING", "A Python file could not be decoded; comparison refused") from None
